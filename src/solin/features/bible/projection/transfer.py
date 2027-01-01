"""Portable .solinbibletheme v1 packages for a single personal theme."""

from contextlib import ExitStack
from dataclasses import asdict, fields
from pathlib import Path
from threading import Event
from uuid import uuid4

from solin.core.media.image_package import ImagePackage
from solin.core.media.managed_images import MAX_IMAGE_BYTES

from .storage import PersonalTheme
from .themes import Theme

_DESIGN_FIELDS = frozenset(field.name for field in fields(Theme))


def _decode(raw: object) -> PersonalTheme:
    if (
        not isinstance(raw, dict)
        or raw.keys() != {"name", "design"}
        or not isinstance(raw["name"], str)
        or not isinstance(raw["design"], dict)
        or raw["design"].keys() != _DESIGN_FIELDS
    ):
        raise ValueError("Invalid Bible theme record")
    return PersonalTheme(uuid4().hex, raw["name"], Theme(**raw["design"]))


_PACKAGE: ImagePackage[PersonalTheme] = ImagePackage(
    mime=b"application/vnd.solin.bible-theme+zip",
    format="com.solin.bible-theme",
    version=1,
    record_key="theme",
    max_images=1,
    max_manifest=64 * 1024,
    max_package=MAX_IMAGE_BYTES + 1024**2,
    encode=lambda theme: {"name": theme.name, "design": asdict(theme.design)},
    decode=_decode,
    images=lambda theme: (theme.design.image,) if theme.design.image else (),
)


def export_theme(theme: PersonalTheme, path: Path, assets: Path, stop: Event) -> None:
    """Export the design and its optional background without profile identity."""
    _PACKAGE.write(theme, path, assets, stop)


def import_theme(path: Path, assets: Path, stop: Event, *, batch: ExitStack | None = None) -> PersonalTheme:
    """Install verified artwork and return an unsaved theme with a new local key."""
    return _PACKAGE.read(path, assets, stop, batch=batch)
