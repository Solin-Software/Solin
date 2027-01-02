"""Worker-side exchange of a single versioned record with managed PNGs."""

import io
import json
import os
import stat
from collections.abc import Callable, Iterable, Mapping
from contextlib import ExitStack
from dataclasses import dataclass
from hashlib import sha256
from itertools import chain
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from threading import Event
from typing import IO
from zipfile import ZIP_STORED, BadZipFile, ZipFile

from . import managed_images

_MAX_READ = 2 * 1024**2
_CHUNK = 1024**2


def _check(stop: Event) -> None:
    if stop.is_set():
        raise InterruptedError("Package transfer cancelled")


def _copy(src: IO[bytes], dst: IO[bytes], name: str, size: int, stop: Event) -> None:
    checksum = sha256()
    remaining = size
    while remaining:
        _check(stop)
        block = src.read(min(_CHUNK, remaining))
        if not block:
            raise ValueError("Truncated image")
        dst.write(block)
        checksum.update(block)
        remaining -= len(block)
    if src.read(1) or name != checksum.hexdigest() + ".png":
        raise ValueError("Image checksum mismatch")


class _PackageFile(io.BufferedReader):
    """Bound the ZIP central directory before ZipFile allocates its entry list."""

    def read(self, size: int | None = -1, /) -> bytes:
        if size is None or size < 0:
            size = os.fstat(self.fileno()).st_size - self.tell()
        if not 0 <= size <= _MAX_READ:
            raise ValueError("Oversized ZIP read")
        return super().read(size)


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate manifest key")
    return result


@dataclass(frozen=True, slots=True)
class ImagePackage[T]:
    """The feature owns record validation, identity and image references."""

    mime: bytes
    format: str
    version: int
    record_key: str
    max_images: int
    max_manifest: int
    max_package: int
    encode: Callable[[T], dict[str, object]]
    decode: Callable[[object], T]
    images: Callable[[T], Iterable[str]]

    def _names(self, item: T) -> tuple[str, ...]:
        names = tuple(dict.fromkeys(self.images(item)))
        if len(names) > self.max_images or not all(map(managed_images.is_asset, names)):
            raise ValueError("Invalid managed image references")
        return names

    def write(
        self,
        item: T,
        path: Path,
        assets: Path | Mapping[str, Path],
        stop: Event,
        *,
        protected: Iterable[Path] = (),
    ) -> None:
        """Replace the destination only after all bytes have been validated and flushed."""
        _check(stop)
        names = self._names(item)
        # A package can combine several independent, content-addressed libraries.
        sources = {name: (assets if isinstance(assets, Path) else assets[name]) / name for name in names}
        for directory in {source.parent for source in sources.values()}:
            managed_images.check_directory(directory)
        if path.exists():
            for original in chain(protected, sources.values()):
                if original.exists() and original.samefile(path):
                    raise ValueError("Destination would overwrite artwork")
        manifest = json.dumps(
            {"format": self.format, "schema_version": self.version, self.record_key: self.encode(item)},
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        ).encode()
        if len(manifest) > self.max_manifest:
            raise ValueError("Oversized manifest")
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=path.parent, suffix=".part", delete_on_close=False) as stream:
            with ZipFile(stream, "w") as archive:
                archive.writestr("mimetype", self.mime)
                archive.writestr("manifest.json", manifest)
                for name, source in sources.items():
                    _check(stop)
                    info = source.lstat()
                    if not stat.S_ISREG(info.st_mode):
                        raise ValueError("Unsafe image path")
                    if (
                        info.st_size > managed_images.MAX_IMAGE_BYTES
                        or stream.tell() + info.st_size > self.max_package
                    ):
                        raise ValueError("Oversized image package")
                    managed_images.read_png(source)
                    with source.open("rb") as src, archive.open(f"assets/{name}", "w") as dst:
                        _copy(src, dst, name, info.st_size, stop)
            if stream.tell() > self.max_package:
                raise ValueError("Oversized image package")
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            _check(stop)
            os.replace(stream.name, path)

    def _read_manifest(self, archive: ZipFile) -> T:
        entries = archive.infolist()
        if not 2 <= len(entries) <= self.max_images + 2 or len(set(archive.namelist())) != len(entries):
            raise ValueError("Invalid package entry count")
        for info in entries:
            if (
                info.orig_filename != info.filename
                or info.flag_bits & 1
                or info.compress_type != ZIP_STORED
                or info.compress_size != info.file_size
                or (info.filename.startswith("assets/") and info.file_size > managed_images.MAX_IMAGE_BYTES)
                or stat.S_IFMT(info.external_attr >> 16) not in (0, stat.S_IFREG)
            ):
                raise ValueError("Unsafe package entry")
        marker = entries[0]
        if (
            marker.filename != "mimetype"
            or marker.header_offset != 0
            or marker.file_size != len(self.mime)
            or archive.read(marker) != self.mime
            or "manifest.json" not in archive.namelist()
            or archive.getinfo("manifest.json").file_size > self.max_manifest
        ):
            raise ValueError("Invalid package header")
        raw = json.loads(archive.read("manifest.json").decode(), object_pairs_hook=_unique)
        if (
            not isinstance(raw, dict)
            or raw.keys() != {"format", "schema_version", self.record_key}
            or raw["format"] != self.format
            or type(raw["schema_version"]) is not int
            or raw["schema_version"] != self.version
        ):
            raise ValueError("Unsupported package manifest")
        return self.decode(raw[self.record_key])

    def read(self, path: Path, assets: Path, stop: Event, *, batch: ExitStack | None = None) -> T:
        """Validate the record and stage every image before publishing any."""
        _check(stop)
        if not path.is_file() or path.stat().st_size > self.max_package:
            raise ValueError("Invalid image package")
        with ExitStack() as rollback:
            try:
                with _PackageFile(io.FileIO(path, "rb")) as stream, ZipFile(stream) as archive:
                    item = self._read_manifest(archive)
                    names = self._names(item)
                    if set(archive.namelist()) != {
                        "mimetype",
                        "manifest.json",
                        *(f"assets/{name}" for name in names),
                    }:
                        raise ValueError("Missing or unexpected package assets")
                    _check(stop)
                    if names:
                        _import_images(archive, names, assets, stop, rollback)
            except (BadZipFile, EOFError, RecursionError, NotImplementedError, OverflowError) as exc:
                raise ValueError("Invalid image package") from exc
            _check(stop)
            # An importing library can retain ownership until its database commit.
            installed = rollback.pop_all()
            if batch is not None:
                batch.callback(installed.close)
            return item


def _import_images(
    archive: ZipFile, names: tuple[str, ...], assets: Path, stop: Event, rollback: ExitStack
) -> None:
    managed_images.check_directory(assets)
    assets.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=assets) as directory:
        staging = Path(directory)
        for name in names:
            _check(stop)
            local = staging / name
            entry = archive.getinfo(f"assets/{name}")
            with archive.open(entry) as src, local.open("xb") as dst:
                _copy(src, dst, name, entry.file_size, stop)
            _check(stop)
            managed_images.read_png(local)
        for name in names:
            _check(stop)
            target = assets / name
            if managed_images.publish_image(staging / name, target):
                rollback.callback(target.unlink, missing_ok=True)


def available_name(name: str, taken: set[str]) -> str:
    """Reserve a distinct display name within the shared 120-character limit."""
    candidate = name
    index = 1
    while candidate.casefold() in taken:
        index += 1
        suffix = f" ({index})"
        candidate = name[: 120 - len(suffix)] + suffix
    taken.add(candidate.casefold())
    return candidate
