"""Worker-owned exchange of one profile and its managed artwork."""

import json
import re
import shutil
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from typing import NamedTuple

from solin.core.media import managed_images
from solin.core.media.image_package import ImagePackage
from solin.version import VERSION

from ..bible.projection.storage import asset_directory as bible_directory
from ..compositions.repository import asset_directory as composition_directory
from . import portable
from . import transfer_timer as timer
from . import transfer_visuals as visuals
from .model import BIBLE_DEFAULT_THEME, BIBLE_THEMES, ProfileData

EXTENSION = ".solinprofile"


class _Section(NamedTuple):
    read: Callable[[sqlite3.Connection, str], dict | None]
    validate: Callable[[object], dict]
    write: Callable[[sqlite3.Connection, str, dict], None]


_SECTIONS = {
    "scenes": _Section(visuals.read_scenes, visuals.validate_scenes, visuals.write_scenes),
    "compositions": _Section(
        visuals.read_compositions, visuals.validate_compositions, visuals.write_compositions
    ),
    "bible_themes": _Section(
        visuals.read_bible_themes, visuals.validate_bible_themes, visuals.write_bible_themes
    ),
    "timer": _Section(timer.read_timer, timer.validate_timer, timer.write_timer),
    "yeartext": _Section(timer.read_yeartext, timer.validate_yeartext, timer.write_yeartext),
}


@dataclass(frozen=True)
class Preview:
    name: str
    skipped: tuple[str, ...]


def _artwork(database: Path, key: str, sections: dict) -> Iterator[tuple[Path, set[str]]]:
    if "compositions" in sections:
        yield composition_directory(database, key), visuals.composition_images(sections["compositions"])
    if "bible_themes" in sections:
        yield bible_directory(database, key), visuals.bible_images(sections["bible_themes"])


@dataclass(frozen=True)
class ImportPlan:
    preview: Preview
    data: ProfileData
    sections: dict
    staging: Path

    def install(self, database: Path, key: str, rollback: ExitStack, stop: Event) -> None:
        """Publish only referenced images into a fresh UUID before taking the write lock."""
        for directory, names in _artwork(database, key, self.sections):
            if not names:
                continue
            managed_images.check_directory(directory)
            directory.mkdir(parents=True)
            rollback.callback(directory.rmdir)
            for name in names:
                if stop.is_set():
                    raise InterruptedError
                target = directory / name
                rollback.callback(target.unlink, missing_ok=True)
                shutil.copyfile(self.staging / name, target)
                if managed_images.digest(target) != target.stem:
                    raise ValueError("Profile image changed before confirmation")

    def apply(self, db: sqlite3.Connection, key: str) -> None:
        for name, value in self.sections.items():
            _SECTIONS[name].write(db, key, value)


def _record(raw: object) -> dict:
    if (
        not isinstance(raw, dict)
        or not isinstance(raw.get("images"), list)
        or not all(managed_images.is_asset(name) for name in raw["images"])
        or len(set(raw["images"])) != len(raw["images"])
    ):
        raise ValueError("Invalid profile manifest")
    # Reject invalid Unicode and non-finite JSON numbers before any SQLite writes.
    json.dumps(raw, ensure_ascii=False, allow_nan=False).encode()
    return raw


_PACKAGE = ImagePackage[dict](
    mime=b"application/vnd.solin.profile+zip",
    format="com.solin.profile",
    version=1,
    record_key="profile",
    max_images=1024,
    max_manifest=2 * 1024**2,
    max_package=512 * 1024**2,
    encode=lambda record: record,
    decode=_record,
    images=lambda record: record["images"],
)


def snapshot(db: sqlite3.Connection, key: str, name: str, data: ProfileData) -> dict:
    settings = portable.encode(data)
    for group, section in _SECTIONS.items():
        if (value := section.read(db, key)) is not None:
            settings[group] = value
    return {"solin": VERSION, "name": name, "settings": settings}


def write(database: Path, key: str, path: Path, record: dict, stop: Event) -> None:
    if path.suffix.lower() != EXTENSION or not path.is_absolute() or path.is_symlink():
        raise ValueError("Invalid profile destination")
    sources = {
        name: directory for directory, names in _artwork(database, key, record["settings"]) for name in names
    }
    _PACKAGE.write(dict(record, images=sorted(sources)), path, sources, stop, protected=(database,))


def _resolve_themes(data: ProfileData, sections: dict, skipped: list[str]) -> ProfileData:
    themes: set[str] = set(BIBLE_THEMES)
    if "bible_themes" in sections:
        themes.update(visuals.bible_keys(sections["bible_themes"]))
    fonts = tuple(font for font in data.bible_fonts if font.theme in themes)
    if fonts != data.bible_fonts:
        skipped.append("bible_fonts")
        data = replace(data, bible_fonts=fonts)
    if data.options.bible_theme not in themes:
        skipped.append("options.bible_theme")
        data = replace(data, options=replace(data.options, bible_theme=BIBLE_DEFAULT_THEME))
    return data


def _prepare(record: dict, staging: Path) -> ImportPlan:
    settings = record.get("settings")
    if (
        not isinstance(record.get("name"), str)
        or not isinstance(settings, dict)
        or not isinstance(settings.get("options"), dict)
        or not settings["options"]
    ):
        raise ValueError("Missing profile settings")
    skipped: list[str] = []
    sections = {}
    for group, section in _SECTIONS.items():
        if group in settings:
            try:
                sections[group] = section.validate(settings.pop(group))
            except portable.INVALID:
                skipped.append(group)
    images = set(record["images"])
    for group, references in (
        ("compositions", visuals.composition_images),
        ("bible_themes", visuals.bible_images),
    ):
        if group in sections and not references(sections[group]) <= images:
            raise ValueError("Missing profile artwork")
    data = _resolve_themes(portable.decode(settings, skipped), sections, skipped)
    if len(skipped) > 256 or any(not re.fullmatch(r"[\w.-]{1,100}", field) for field in skipped):
        raise ValueError("Invalid profile setting names")
    preview = Preview(record["name"], tuple(skipped))
    return ImportPlan(preview, data, sections, staging)


@contextmanager
def stage(path: Path, stop: Event) -> Iterator[ImportPlan]:
    """Keep validated bytes private until confirmation, cancellation or worker shutdown."""
    if not path.is_absolute():
        raise ValueError("Invalid profile source")
    with TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        staging = Path(folder)
        record = _PACKAGE.read(path, staging, stop)
        plan = _prepare(record, staging)
        yield plan
