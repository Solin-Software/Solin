"""Profile-local composition snapshots for a serial worker."""

import json
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from solin.core.media import managed_images

from .model import MAX_PRESETS, Preset

PALETTE_SIZE = 16
SWATCH = re.compile(r"#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?")


@dataclass(frozen=True, slots=True)
class Library:
    presets: tuple[Preset, ...] = ()
    last: str = ""
    confirm: bool = False
    automatic: bool = True
    palette: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if (
            not isinstance(self.presets, tuple)
            or len(self.presets) > MAX_PRESETS
            or any(not isinstance(item, Preset) for item in self.presets)
            or len({item.id for item in self.presets}) != len(self.presets)
        ):
            raise ValueError("Invalid composition presets")
        if (
            not isinstance(self.last, str)
            or type(self.confirm) is not bool
            or type(self.automatic) is not bool
        ):
            raise ValueError("Invalid composition preferences")
        if (
            not isinstance(self.palette, tuple)
            or len(self.palette) > PALETTE_SIZE
            or any(not isinstance(color, str) or not SWATCH.fullmatch(color) for color in self.palette)
        ):
            raise ValueError("Invalid composition palette")

    def sources(self) -> set[str]:
        return {
            layer.source
            for preset in self.presets
            for layer in preset.document.layers
            if managed_images.is_asset(layer.source)
        }


def encode(library: Library) -> str:
    return json.dumps(
        {
            "presets": [preset.to_record() for preset in library.presets],
            "last": library.last,
            "confirm": library.confirm,
            "automatic": library.automatic,
            "palette": library.palette,
        },
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    )


def _decode(payload: str) -> Library:
    raw = json.loads(payload)
    if (
        not isinstance(raw, dict)
        or raw.keys() != {"presets", "last", "confirm", "automatic", "palette"}
        or not isinstance(raw["presets"], list)
        or len(raw["presets"]) > MAX_PRESETS
        or not isinstance(raw["palette"], list)
    ):
        raise ValueError("Invalid composition library")
    return Library(
        tuple(Preset.from_record(item) for item in raw["presets"]),
        raw["last"],
        raw["confirm"],
        raw["automatic"],
        tuple(raw["palette"]),
    )


def asset_directory(database: Path, profile_id: str) -> Path:
    return database.with_name(database.name + ".compositions") / str(UUID(profile_id))


class Repository:
    def __init__(self, database: Path, profile_id: str):
        self.assets = asset_directory(database, profile_id)
        self._uri = database.absolute().as_uri() + "?mode=rw"
        self._profile = profile_id
        self._revision: int | None = None

    def load(self) -> Library:
        with closing(sqlite3.connect(self._uri, uri=True)) as db:
            row = db.execute(
                "SELECT c.revision, c.library FROM profiles p "
                "LEFT JOIN composition_libraries c ON c.profile_id=p.id WHERE p.id=?",
                (self._profile,),
            ).fetchone()
        if row is None:
            raise KeyError(self._profile)
        library = Library() if row[0] is None else _decode(row[1])
        sources = library.sources()
        if sources:
            managed_images.check_directory(self.assets)
            if any((self.assets / source).is_symlink() for source in sources):
                raise ValueError("Unsafe composition image")
        if self._revision is None:
            managed_images.collect(self.assets, sources)
        self._revision = row[0] or 0
        return library

    def save(self, library: Library) -> None:
        payload = encode(library)
        with closing(sqlite3.connect(self._uri, uri=True)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            row = db.execute(
                """INSERT INTO composition_libraries(profile_id,revision,library) VALUES (?,1,?)
                   ON CONFLICT(profile_id) DO UPDATE SET library=excluded.library,revision=revision+1
                   WHERE ? IS NULL OR revision=? RETURNING revision""",
                (self._profile, payload, self._revision, self._revision),
            ).fetchone()
            if row is None:
                raise ValueError("Composition library changed")
        self._revision = row[0]
