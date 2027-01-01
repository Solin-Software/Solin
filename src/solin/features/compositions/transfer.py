"""Portable .solincomposition v1 packages. Run on a worker with profile-owned assets."""

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from threading import Event
from uuid import uuid4

from solin.core.media.image_package import ImagePackage

from .model import MAX_LAYERS, Preset
from .presets import asset_path

INCLUDE_HIDDEN_LAYERS = False


def _sources(preset: Preset) -> Iterator[str]:
    """Built-in artwork travels by reference, managed images by checksum."""
    for layer in preset.document.layers:
        if layer.kind != "image":
            continue
        builtin = asset_path(layer.source)
        if builtin is None:
            yield layer.source
        elif not builtin.is_file():
            raise ValueError("Missing built-in composition image")


_PACKAGE: ImagePackage[Preset] = ImagePackage(
    mime=b"application/vnd.solin.composition+zip",
    format="com.solin.composition",
    version=1,
    record_key="preset",
    max_images=MAX_LAYERS,
    max_manifest=2 * 1024**2,
    max_package=256 * 1024**2,
    encode=Preset.to_record,
    decode=lambda raw: replace(Preset.from_record(raw), id=uuid4().hex),
    images=_sources,
)


def _other_artwork(preset: Preset, assets: Path) -> Iterator[Path]:
    """The package writer already protects the PNGs it embeds."""
    for layer in preset.document.layers:
        if layer.kind != "image":
            continue
        if builtin := asset_path(layer.source):
            yield builtin
        elif not layer.visible:
            yield assets / layer.source


def export_preset(preset: Preset, path: Path, assets: Path, stop: Event) -> None:
    """Protect built-ins and omitted artwork as well as the packaged PNGs."""
    protected = _other_artwork(preset, assets)
    if not INCLUDE_HIDDEN_LAYERS:
        visible = tuple(layer for layer in preset.document.layers if layer.visible)
        preset = replace(preset, document=replace(preset.document, layers=visible))
    _PACKAGE.write(preset, path, assets, stop, protected=protected)


def import_preset(path: Path, assets: Path, stop: Event) -> Preset:
    """Return a validated snapshot with a fresh preset identity."""
    return _PACKAGE.read(path, assets, stop)
