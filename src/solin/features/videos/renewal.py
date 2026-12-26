"""Worker operations that fetch and save one part of the catalog. Failures become reasons."""

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from threading import Event
from time import time

from solin.core.jw import videos
from solin.core.jw.videos import VideoSection

from . import storage
from .catalog import Edition, Entry, entries


@dataclass(frozen=True, slots=True)
class Renewal[T]:
    """A storage error accompanies a usable value. Other errors replace it."""

    value: T | None
    error: str = ""


def renew_index(database: Path, language: str, stop: Event) -> Renewal[tuple[VideoSection, ...]]:
    try:
        sections = videos.fetch_sections(language)
    except (OSError, ValueError) as exc:
        return Renewal(None, _reason(exc))
    try:
        storage.save_index(database, language, sections, stop)
    except (sqlite3.Error, OSError):
        return Renewal(sections, "storage")
    return Renewal(sections)


def renew_latest(language: str) -> Renewal[tuple[Entry, ...]]:
    try:
        return Renewal(entries(videos.fetch_latest(language)))
    except (OSError, ValueError) as exc:
        return Renewal(None, _reason(exc))


def renew_section(
    database: Path, language: str, section: VideoSection, retained: bool, stop: Event
) -> Renewal[Edition]:
    try:
        items = videos.fetch_section(language, section.key, stop)
        if retained and not items:
            raise ValueError("Refusing to replace a usable section with an empty one")
    except (OSError, ValueError) as exc:
        return Renewal(None, _reason(exc))
    edition = Edition(section, entries(items), time())
    try:
        storage.save_section(database, language, edition, stop)
    except (sqlite3.Error, OSError):
        return Renewal(edition, "storage")
    return Renewal(edition)


def _reason(exc: Exception) -> str:
    return "network" if isinstance(exc, OSError) else "unavailable"
