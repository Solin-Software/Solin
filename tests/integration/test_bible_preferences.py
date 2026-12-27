"""Bible projection preferences across profile sessions and storage failures."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import cast

import pytest
from PySide6.QtCore import QObject
from PySide6.QtTest import QSignalSpy

from solin.features.bible.projection.themes import THEMES
from solin.features.profiles.model import BibleStyle, Options, ProfileData
from solin.features.profiles.preferences import Preferences
from solin.features.profiles.repository import ProfileRepository
from tests.support.qt import dispose


@pytest.fixture
def owner() -> Iterator[QObject]:
    root = QObject()
    try:
        yield root
    finally:
        dispose(root)


@pytest.fixture
def database(tmp_path: Path) -> Path:
    return tmp_path / "solin.sqlite3"


def test_style_publishes_only_effective_valid_batches(owner: QObject) -> None:
    prefs = Preferences(ProfileData(), owner)
    style = QSignalSpy(prefs.bibleStyleChanged)
    changed = QSignalSpy(prefs.changed)
    assert prefs.bible_style == BibleStyle("paper", "", 100, False)
    prefs.set_bible_style(theme="unknown", scale=125)
    prefs.set_bible_style(theme="night", family="A\0B")
    prefs.set_bible_style(family="  ", separate=True)
    prefs.set_bible_style(scale=74, separate=True)
    prefs.set_bible_style(scale=151, theme="blue")
    prefs.set_bible_style(scale=cast(int, 110.5))
    prefs.set_bible_style(theme="margin", separate=cast(bool, 1))
    assert not prefs.pending
    prefs.set_bible_style(theme="reading", family="Noto Serif", scale=150, separate=True)
    prefs.set_bible_style(family="Noto Serif", scale=150)
    prefs.frozen = True
    prefs.set_bible_style(theme="night", separate=False)
    assert prefs.bible_style == BibleStyle("reading", "Noto Serif", 150, True)
    assert (style.count(), changed.count()) == (1, 1)


def test_all_projection_themes_round_trip_and_cascade_on_removal(database: Path, owner: QObject) -> None:
    with closing(ProfileRepository(database)) as store:
        prefs = Preferences(ProfileData(), owner)
        for index, theme in enumerate(THEMES):
            prefs.set_bible_style(theme=theme, scale=101 + index)
        key = store.create("Hall", prefs.data)
        store.close()
        current = Preferences(store.load(key), owner)
        for index, theme in enumerate(THEMES):
            current.set_bible_style(theme=theme)
            assert current.bible_style == BibleStyle(theme, "", 101 + index, False)
        assert not current.pending
        store.remove(key)
        with closing(sqlite3.connect(database)) as db:
            assert db.execute("SELECT 1 FROM bible_fonts WHERE profile_id=?", (key,)).fetchone() is None


def test_each_theme_remembers_its_font_and_reset_across_reopens(database: Path, owner: QObject) -> None:
    with closing(ProfileRepository(database)) as store:
        prefs = Preferences(ProfileData(), owner)
        prefs.set_bible_style(theme="reading", family="Noto Serif", scale=75, separate=True)
        key = store.create("Hall", prefs.data)
        other = store.create("Other")
        prefs = Preferences(store.load(key), owner)
        prefs.set_bible_style(theme="night")
        assert prefs.bible_style == BibleStyle("night", "", 100, True)
        prefs.set_bible_style(family="游明朝", scale=150)
        prefs.set_bible_style(theme="blue", scale=115)
        store.update(key, prefs.take_changes())
        store.close()
        prefs = Preferences(store.load(key), owner)
        assert prefs.bible_style == BibleStyle("blue", "", 115, True)
        prefs.set_bible_style(theme="reading")
        assert prefs.bible_style == BibleStyle("reading", "Noto Serif", 75, True)
        prefs.set_bible_style(theme="night")
        assert prefs.bible_style == BibleStyle("night", "游明朝", 150, True)
        prefs.set_bible_style(family="", scale=100, separate=False)
        store.update(key, prefs.take_changes())
        store.close()
        assert store.load(key) == prefs.data
        assert Preferences(store.load(key), owner).bible_style == BibleStyle("night", "", 100, False)
        assert store.load(other) == ProfileData()


def test_stale_edits_merge_across_themes_and_within_one_font(database: Path, owner: QObject) -> None:
    with closing(ProfileRepository(database)) as first, closing(ProfileRepository(database)) as second:
        key = first.create("Hall")
        local = Preferences(first.load(key), owner)
        remote = Preferences(second.load(key), owner)
        initial_theme = local.bible_style.theme
        local.set_bible_style(family="Serif", separate=True)
        local.set_bible_style(theme="graphite", scale=120)
        remote.set_bible_style(scale=90)
        remote.setTheme(2)
        first.update(key, local.take_changes())
        second.update(key, remote.take_changes())
        current = Preferences(first.load(key), owner)
        assert current.bible_style == BibleStyle("graphite", "", 120, True)
        assert current.data.options.theme == 2
        current.set_bible_style(theme=initial_theme)
        assert current.bible_style == BibleStyle(initial_theme, "Serif", 90, True)
        remote = Preferences(second.load(key), owner)
        remote.set_bible_style(theme=initial_theme, scale=130)
        current.set_bible_style(family="", scale=100)
        first.update(key, current.take_changes())
        second.update(key, remote.take_changes())
        assert Preferences(first.load(key), owner).bible_style == BibleStyle(initial_theme, "", 130, True)


def test_failed_save_rolls_back_and_retries_with_newer_edits(database: Path, owner: QObject) -> None:
    with closing(ProfileRepository(database)) as store:
        key = store.create("Hall")
        prefs = Preferences(store.load(key), owner)
        prefs.set_bible_style(theme="margin", scale=125, separate=True)
        failed = prefs.take_changes()
        prefs.set_bible_style(family="Serif", scale=110)
        with closing(sqlite3.connect(database)) as db:
            db.execute("""CREATE TRIGGER reject AFTER INSERT ON bible_fonts
                          BEGIN SELECT RAISE(FAIL, 'storage error'); END""")
            with pytest.raises(sqlite3.IntegrityError):
                store.update(key, failed)
            db.execute("DROP TRIGGER reject")
        prefs.restore(failed)
        assert store.load(key) == ProfileData()
        assert prefs.pending
        store.update(key, prefs.take_changes())
        store.close()
        assert Preferences(store.load(key), owner).bible_style == BibleStyle("margin", "Serif", 110, True)


def test_invalid_stored_scale_cannot_enter_a_session(database: Path) -> None:
    with closing(ProfileRepository(database)) as store:
        key = store.create("Hall")
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("PRAGMA ignore_check_constraints=ON")
            db.execute("INSERT INTO bible_fonts VALUES (?, 'night', '', 0)", (key,))
        with pytest.raises(ValueError):
            store.load(key)


def _restore_v47_options(db: sqlite3.Connection) -> None:
    db.execute("ALTER TABLE profiles DROP COLUMN bible_theme")
    db.execute("ALTER TABLE profiles DROP COLUMN bible_separate")
    db.execute("PRAGMA user_version=47")


def test_v47_upgrade_preserves_options_and_enforces_constraints(database: Path) -> None:
    initial = ProfileData(Options(media_language="T", theme=1))
    with closing(ProfileRepository(database)) as store:
        key = store.create("Hall", initial)
        store.close()
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("DROP TABLE bible_fonts")
            _restore_v47_options(db)
        assert store.load(key) == initial
        with closing(sqlite3.connect(database)) as db:
            with pytest.raises(sqlite3.IntegrityError):
                db.execute("UPDATE profiles SET bible_theme='unknown'")
            with pytest.raises(sqlite3.IntegrityError):
                db.execute("UPDATE profiles SET bible_separate=2")
            with pytest.raises(sqlite3.IntegrityError):
                db.execute("INSERT INTO bible_fonts VALUES (?, 'reading', '', 151)", (key,))


def test_incompatible_font_table_rolls_back_v47_upgrade(database: Path) -> None:
    with closing(ProfileRepository(database)) as store:
        key = store.create("Hall")
        store.close()
        with closing(sqlite3.connect(database)) as db:
            db.execute("ALTER TABLE bible_fonts RENAME COLUMN scale TO unknown")
            _restore_v47_options(db)
            with pytest.raises(sqlite3.DatabaseError):
                store.load(key)
            assert db.execute("PRAGMA user_version").fetchone() == (47,)
            assert "bible_theme" not in {row[1] for row in db.execute("PRAGMA table_info(profiles)")}
            assert db.execute("SELECT id FROM profiles").fetchone() == (key,)
