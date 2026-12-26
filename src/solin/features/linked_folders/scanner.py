# pyright: strict
"""Worker-side linked folder discovery and portable playlist mutations."""

import ntpath
import os
import re
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from threading import Lock
from typing import Literal
from unicodedata import normalize

_MEETING = re.compile(r"(\d{4}-\d{2}-\d{2})\s+(MW|WE)", re.IGNORECASE)
# Serialize the sibling check and mutation even on case-sensitive filesystems.
_MUTATION = Lock()


@dataclass(frozen=True, slots=True)
class Folder:
    path: Path
    kind: Literal["playlist", "midweek", "weekend"]
    monday: date | None

    @property
    def name(self) -> str:
        return self.path.name

    @property
    def meeting_tag(self) -> str:
        return {"midweek": "MW", "weekend": "WE"}.get(self.kind, "")


def _meeting(name: str) -> tuple[date, str] | None:
    match = _MEETING.fullmatch(name.strip())
    if not match:
        return None
    try:
        day = date.fromisoformat(match[1])
    except ValueError:
        return None
    return day - timedelta(days=day.weekday()), match[2].upper()


def classify(folder: Path) -> Folder:
    if match := _meeting(folder.name):
        monday, tag = match
        return Folder(folder, "midweek" if tag == "MW" else "weekend", monday)
    return Folder(folder, "playlist", None)


def name_key(name: str) -> str:
    return normalize("NFC", normalize("NFC", name).casefold())


def scan_root(root: Path) -> tuple[Folder, ...]:
    """List immediate folders without opening their contents or initializing sync."""
    folders: dict[str, Folder] = {}
    with os.scandir(root.absolute()) as entries:
        for entry in entries:
            if entry.name.startswith(".") or not entry.is_dir(follow_symlinks=False) or entry.is_junction():
                continue
            key = name_key(entry.name)
            if key in folders:
                raise ValueError("Ambiguous linked folder names")
            folders[key] = classify(Path(entry.path))
    return tuple(folders[key] for key in sorted(folders))


def validate_component(name: object) -> str:
    """Accept one visible NFC component, applying Windows restrictions on every OS."""
    if not isinstance(name, str):
        raise ValueError("Expected a name")
    name = normalize("NFC", name)
    if (
        not name
        or name.strip() != name
        or name.startswith(".")
        or any(c in name for c in "/\\:\x7f")
        or ntpath.isreserved(name)
        or name.partition(".")[0].rstrip(" ").upper() == "CLOCK$"
        or len(name.encode("utf-8")) > 255
        or len(name.encode("utf-16-le")) > 510
    ):
        raise ValueError("Invalid portable name")
    return name


def validate_playlist_name(name: object) -> str:
    name = validate_component(name)
    if _meeting(name):
        raise ValueError("Name reserved for a meeting")
    return name


def _destination(root: Path, name: str, original: str | None = None) -> Path:
    name = validate_playlist_name(name)
    key = name_key(name)
    if any(entry != original and name_key(entry) == key for entry in os.listdir(root)):
        raise ValueError("Name already in use")
    return root / name


def create_folder(root: Path, name: str) -> Path:
    with _MUTATION:
        target = _destination(root.absolute(), name)
        target.mkdir()
        return target


def rename_folder(folder: Path, name: str) -> Path:
    with _MUTATION:
        folder = folder.absolute()
        if (
            not folder.name
            or folder.name.startswith(".")
            or folder.is_symlink()
            or folder.is_junction()
            or _meeting(folder.name)
        ):
            raise ValueError("Expected a linked playlist folder")
        if not folder.is_dir():
            raise NotADirectoryError(folder)
        target = _destination(folder.parent, name, folder.name)
        if target.name != folder.name:
            folder.rename(target)
        return target
