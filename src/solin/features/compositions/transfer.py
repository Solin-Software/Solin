"""Portable .solincomposition v1 packages. Run on a worker with profile-owned assets."""

import io
import json
import os
import stat
from contextlib import ExitStack, closing
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from threading import Event
from typing import IO
from uuid import uuid4
from zipfile import ZIP_STORED, BadZipFile, ZipFile

from PySide6.QtCore import QFile, QIODevice
from PySide6.QtGui import QImageReader

from .images import check_directory, publish_image
from .model import MAX_LAYERS, Preset, is_asset
from .presets import asset_path

INCLUDE_HIDDEN_LAYERS = False
_MIME = b"application/vnd.solin.composition+zip"
_FORMAT = "com.solin.composition"
_VERSION = 1
_MAX_MANIFEST = 2 * 1024**2
_MAX_IMAGE = 80 * 1024**2
_MAX_PACKAGE = 256 * 1024**2
_MAX_PNG_HEADER = 1024**2
_PNG_END = b"\0\0\0\0IEND\xae\x42\x60\x82"
_CHUNK = 1024**2


def _check(stop: Event) -> None:
    if stop.is_set():
        raise InterruptedError("Composition transfer cancelled")


def _sources(preset: Preset) -> list[str]:
    """The layer sources are the manifest's checksums. Only managed PNGs travel."""
    sources = {}
    for layer in preset.document.layers:
        if layer.kind != "image":
            continue
        builtin = asset_path(layer.source)
        if builtin is not None:
            if not builtin.is_file():
                raise ValueError("Missing built-in composition image")
        elif is_asset(layer.source):
            sources[layer.source] = None
        else:
            raise ValueError("Unknown composition image")
    return list(sources)


def _validate_png(path: Path) -> None:
    # Qt can decode a default frame without reporting animation or a missing end chunk.
    with closing(QFile(str(path))) as device:
        if not device.open(QIODevice.OpenModeFlag.ReadOnly):
            raise OSError(device.errorString())
        if not device.seek(8):
            raise ValueError("Missing PNG header")
        for _ in range(256):
            header = device.read(8).data()
            kind = header[4:]
            if kind == b"IDAT":
                break
            if (
                len(header) != 8
                or kind == b"acTL"
                or not device.seek(device.pos() + int.from_bytes(header[:4], "big") + 4)
            ):
                raise ValueError("Invalid or animated PNG")
            if device.pos() > _MAX_PNG_HEADER:
                raise ValueError("Oversized PNG metadata")
        else:
            raise ValueError("Excessive PNG metadata chunks")
        if not device.seek(device.size() - len(_PNG_END)) or device.read(len(_PNG_END)).data() != _PNG_END:
            raise ValueError("Invalid PNG ending")
        device.seek(0)
        reader = QImageReader(device, b"png")
        reader.setAutoDetectImageFormat(False)
        size = reader.size()
        if size.isEmpty() or max(size.width(), size.height()) > 4096:
            raise ValueError("Invalid managed PNG dimensions")
        if reader.read().isNull():
            raise ValueError("Invalid managed PNG")


def _copy(src: IO[bytes], dst: IO[bytes], name: str, size: int, stop: Event) -> None:
    checksum = sha256()
    remaining = size
    while remaining:
        _check(stop)
        block = src.read(min(_CHUNK, remaining))
        if not block:
            raise ValueError("Truncated composition image")
        dst.write(block)
        checksum.update(block)
        remaining -= len(block)
    if src.read(1) or name != checksum.hexdigest() + ".png":
        raise ValueError("Composition image checksum mismatch")


def export_preset(preset: Preset, path: Path, assets: Path, stop: Event) -> None:
    """Publish a complete package atomically without changing the editor snapshot."""
    _check(stop)
    # The output must never overwrite artwork, even when hidden layers are omitted.
    if path.exists():
        for layer in preset.document.layers:
            if layer.kind == "image":
                original = asset_path(layer.source) or assets / layer.source
                if original.exists() and original.samefile(path):
                    raise ValueError("Destination would overwrite composition artwork")
    if not INCLUDE_HIDDEN_LAYERS:
        layers = tuple(layer for layer in preset.document.layers if layer.visible)
        preset = replace(preset, document=replace(preset.document, layers=layers))
    manifest = json.dumps(
        {"format": _FORMAT, "schema_version": _VERSION, "preset": preset.to_record()},
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode()
    if len(manifest) > _MAX_MANIFEST:
        raise ValueError("Oversized composition manifest")
    names = _sources(preset)
    if names:
        check_directory(assets)
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, suffix=".part", delete_on_close=False) as stream:
        with ZipFile(stream, "w") as archive:
            archive.writestr("mimetype", _MIME)
            archive.writestr("manifest.json", manifest)
            for name in names:
                _check(stop)
                source = assets / name
                info = source.lstat()
                if not stat.S_ISREG(info.st_mode):
                    raise ValueError("Unsafe composition image path")
                if info.st_size > _MAX_IMAGE or stream.tell() + info.st_size > _MAX_PACKAGE:
                    raise ValueError("Oversized composition")
                _validate_png(source)
                with source.open("rb") as src, archive.open(f"assets/{name}", "w") as dst:
                    _copy(src, dst, name, info.st_size, stop)
        if stream.tell() > _MAX_PACKAGE:
            raise ValueError("Oversized composition")
        stream.flush()
        os.fsync(stream.fileno())
        stream.close()
        _check(stop)
        os.replace(stream.name, path)


class _PackageFile(io.BufferedReader):
    """Bound the ZIP central directory before ZipFile allocates its entry list."""

    def read(self, size: int | None = -1, /) -> bytes:
        if size is None or size < 0:
            size = os.fstat(self.fileno()).st_size - self.tell()
        if not 0 <= size <= _MAX_MANIFEST:
            raise ValueError("Oversized composition index")
        return super().read(size)


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate manifest key")
    return result


def _read_manifest(archive: ZipFile) -> Preset:
    entries = archive.infolist()
    if not 2 <= len(entries) <= MAX_LAYERS + 2 or len(set(archive.namelist())) != len(entries):
        raise ValueError("Invalid composition entry count")
    for info in entries:
        if (
            info.orig_filename != info.filename
            or info.flag_bits & 1
            or info.compress_type != ZIP_STORED
            or info.compress_size != info.file_size
            or (info.filename.startswith("assets/") and info.file_size > _MAX_IMAGE)
            or stat.S_IFMT(info.external_attr >> 16) not in (0, stat.S_IFREG)
        ):
            raise ValueError("Unsafe composition entry")
    marker = entries[0]
    if (
        marker.filename != "mimetype"
        or marker.header_offset != 0
        or marker.file_size != len(_MIME)
        or archive.read(marker) != _MIME
        or "manifest.json" not in archive.namelist()
        or archive.getinfo("manifest.json").file_size > _MAX_MANIFEST
    ):
        raise ValueError("Invalid composition header")
    raw = json.loads(archive.read("manifest.json").decode(), object_pairs_hook=_unique)
    if (
        not isinstance(raw, dict)
        or raw.keys() != {"format", "schema_version", "preset"}
        or raw["format"] != _FORMAT
        or type(raw["schema_version"]) is not int
        or raw["schema_version"] != _VERSION
    ):
        raise ValueError("Unsupported composition manifest")
    return Preset.from_record(raw["preset"])


def import_preset(path: Path, assets: Path, stop: Event) -> Preset:
    """Validate the complete snapshot and stage its images before publishing any."""
    _check(stop)
    if not path.is_file() or path.stat().st_size > _MAX_PACKAGE:
        raise ValueError("Invalid composition package")
    try:
        with _PackageFile(io.FileIO(path, "rb")) as stream, ZipFile(stream) as archive:
            preset = replace(_read_manifest(archive), id=uuid4().hex)
            names = _sources(preset)
            if set(archive.namelist()) != {
                "mimetype",
                "manifest.json",
                *(f"assets/{name}" for name in names),
            }:
                raise ValueError("Missing or unexpected composition assets")
            _check(stop)
            if names:
                _import_images(archive, names, assets, stop)
            return preset
    except (BadZipFile, EOFError, RecursionError, NotImplementedError, OverflowError) as exc:
        raise ValueError("Invalid composition package") from exc


def _import_images(archive: ZipFile, names: list[str], assets: Path, stop: Event) -> None:
    check_directory(assets)
    assets.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=assets) as directory, ExitStack() as rollback:
        staging = Path(directory)
        for name in names:
            _check(stop)
            local = staging / name
            entry = archive.getinfo(f"assets/{name}")
            with archive.open(entry) as src, local.open("xb") as dst:
                _copy(src, dst, name, entry.file_size, stop)
            _validate_png(local)
        for name in names:
            _check(stop)
            target = assets / name
            if publish_image(staging / name, target):
                rollback.callback(target.unlink, missing_ok=True)
        _check(stop)
        rollback.pop_all()
