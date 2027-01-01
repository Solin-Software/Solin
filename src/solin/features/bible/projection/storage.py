"""Versioned personal Bible themes and profile-owned, content-addressed backgrounds."""

import json
import re
import sqlite3
from contextlib import closing
from dataclasses import asdict, dataclass
from pathlib import Path
from uuid import UUID

from solin.core.media.managed_images import check_directory, collect

from .themes import Theme

MAX_THEMES = 100


def asset_directory(database: Path, profile_id: str) -> Path:
    return database.with_name(database.name + ".bible-themes") / str(UUID(profile_id))


def valid_name(name: str) -> bool:
    return bool(name) and len(name) <= 120 and name == name.strip() and name.isprintable()


@dataclass(frozen=True, slots=True)
class PersonalTheme:
    key: str
    name: str
    design: Theme

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[0-9a-f]{32}", self.key) or not valid_name(self.name):
            raise ValueError("Invalid Bible theme")


type Themes = tuple[PersonalTheme, ...]


def _decode(payload: str) -> Themes:
    items = json.loads(payload)
    if not isinstance(items, list) or len(items) > MAX_THEMES:
        raise ValueError("Invalid theme library")
    themes = tuple(PersonalTheme(item["key"], item["name"], Theme(**item["design"])) for item in items)
    if len({t.key for t in themes}) != len(themes) or len({t.name.casefold() for t in themes}) != len(themes):
        raise ValueError("Duplicate theme")
    return themes


class ThemeRepository:
    """Load once, then compare revisions on every write to prevent lost edits."""

    def __init__(self, database: Path, profile_id: str):
        self.assets = asset_directory(database, profile_id)
        self._uri = database.absolute().as_uri() + "?mode=rw"
        self._profile = profile_id

    def load(self) -> tuple[int, Themes]:
        with closing(sqlite3.connect(self._uri, uri=True)) as db:
            row = db.execute(
                "SELECT b.revision, b.library FROM profiles p "
                "LEFT JOIN bible_theme_libraries b ON b.profile_id=p.id WHERE p.id=?",
                (self._profile,),
            ).fetchone()
        if row is None:
            raise KeyError(self._profile)
        themes = () if row[0] is None else _decode(row[1])
        # Defer collection until the next session. Queued video exports and image
        # batches can still need an old background after a theme is replaced.
        collect(self.assets, {t.design.image for t in themes if t.design.image})
        return row[0] or 0, themes

    def save(self, revision: int, themes: Themes) -> int:
        payload = json.dumps([asdict(t) for t in themes], ensure_ascii=False, allow_nan=False)
        if _decode(payload) != themes:
            raise ValueError("Invalid Bible theme library")
        check_directory(self.assets)
        with closing(sqlite3.connect(self._uri, uri=True)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            if revision:
                result = db.execute(
                    "UPDATE bible_theme_libraries SET library=?, revision=revision+1 "
                    "WHERE profile_id=? AND revision=?",
                    (payload, self._profile, revision),
                )
                if result.rowcount != 1:
                    raise ValueError("Bible themes changed in another session")
            else:
                db.execute(
                    "INSERT INTO bible_theme_libraries(profile_id,revision,library) VALUES (?,1,?)",
                    (self._profile, payload),
                )
        return revision + 1
