"""Worker-owned year text reads and atomic replacements."""

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from threading import Event


@dataclass(frozen=True, slots=True)
class Text:
    language: str
    quote: str = ""
    reference: str = ""
    custom: bool = False


@dataclass(frozen=True, slots=True)
class Edition:
    database: Path
    profile_id: str
    year: int
    language: str

    def read(self, language: str, refresh: bool, stop: Event) -> Text | None:
        """Only the selected media language owns the edit. Fallback uses official text."""
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("BEGIN IMMEDIATE" if refresh else "BEGIN")
            if not refresh and language == self.language:
                row = db.execute(
                    "SELECT quote, reference FROM yeartext_overrides "
                    "WHERE profile_id=? AND year=? AND language=?",
                    (self.profile_id, self.year, language),
                ).fetchone()
                if row:
                    return Text(language, *row, custom=True)
            row = db.execute(
                "SELECT quote, reference FROM yeartext_cache WHERE year=? AND language=?",
                (self.year, language),
            ).fetchone()
            if not row:
                return Text(language)
            if refresh:
                if stop.is_set():
                    return None
                self._clear_override(db)
            return Text(language, *row)

    def write(self, text: Text, refresh: bool, stop: Event) -> Text | None:
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("BEGIN IMMEDIATE")
            # A newer edit can supersede this fetch while SQLite waits for the write lock.
            if stop.is_set():
                return None
            if text.custom:
                db.execute(
                    "INSERT INTO yeartext_overrides(profile_id, year, language, quote, reference) "
                    "VALUES (?, ?, ?, ?, ?) ON CONFLICT(profile_id, year, language) DO UPDATE "
                    "SET quote=excluded.quote, reference=excluded.reference",
                    (self.profile_id, self.year, self.language, text.quote, text.reference),
                )
            else:
                db.execute(
                    "INSERT INTO yeartext_cache(year, language, quote, reference) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(year, language) DO UPDATE "
                    "SET quote=excluded.quote, reference=excluded.reference",
                    (self.year, text.language, text.quote, text.reference),
                )
                if refresh:
                    self._clear_override(db)
            return text

    def _clear_override(self, db: sqlite3.Connection) -> None:
        db.execute(
            "DELETE FROM yeartext_overrides WHERE profile_id=? AND year=? AND language=?",
            (self.profile_id, self.year, self.language),
        )
