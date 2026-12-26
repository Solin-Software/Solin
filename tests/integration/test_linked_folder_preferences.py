# pyright: strict
"""The linked root belongs to one local profile, even while the folder is offline."""

import sqlite3
import sys
from contextlib import closing, nullcontext
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pytest
from PySide6.QtCore import QObject, QSettings
from PySide6.QtTest import QSignalSpy

from solin.features.profiles import legacy
from solin.features.profiles.legacy import LegacyProfile, LegacySource
from solin.features.profiles.model import Changes, Options, ProfileData
from solin.features.profiles.preferences import Preferences
from solin.features.profiles.repository import ProfileRepository


@pytest.mark.skipif(sys.platform != "win32", reason="Windows settings adapter")
def test_windows_import_reads_the_native_watched_folder_group(tmp_path: Path) -> None:
    registry = tmp_path / "profiles.json"
    registry.write_text('{"profiles":[{"id":"hall","name":"Hall"}]}', encoding="utf-8")
    folder = str(tmp_path / "Offline")

    def open_key(_root: object, path: str) -> nullcontext[str]:
        if path != r"Software\Solin_hall\ProjectionPrefs\watched_folder":
            raise FileNotFoundError
        return nullcontext(path)

    with patch.object(legacy, "winreg") as native:
        native.OpenKey.side_effect = open_key
        native.QueryValueEx.return_value = (folder, 1)
        (profile,) = replace(LegacySource.installed(), registry=lambda: registry).read()
        native.QueryValueEx.assert_called_once_with(
            r"Software\Solin_hall\ProjectionPrefs\watched_folder", "path"
        )
        native.CreateKey.assert_not_called()
    assert profile.linked_folder_path == folder


def test_import_reads_only_the_profile_projection_folder_once(tmp_path: Path) -> None:
    registry = tmp_path / "profiles.json"
    registry.write_text('{"profiles":[{"id":"a","name":"A"},{"id":"b","name":"B"}]}', encoding="utf-8")
    offline = tmp_path / "Vídeos #1"

    def settings(organization: str, application: str) -> QSettings:
        return QSettings(str(tmp_path / f"{organization}.{application}.ini"), QSettings.Format.IniFormat)

    for namespace in (("Solin_a", "ProjectionPrefs"), ("Solin_b", "App")):
        prefs = settings(*namespace)
        prefs.setValue("watched_folder/path", str(offline))
        prefs.sync()
    # Exercise the INI adapter on every host without touching the native settings store.
    with (
        patch.object(legacy, "sys", platform="linux"),
        patch.object(legacy, "QSettings", side_effect=settings),
    ):
        sources = replace(LegacySource.installed(), registry=lambda: registry).read()
    with closing(ProfileRepository(tmp_path / "solin.sqlite3")) as store:
        store.import_profiles(sources)
        keys = {name: key for key, name in store.load_catalog().items()}
        current = store.load(keys["A"])
        assert current.options.linked_folder_path == str(offline)
        assert not store.load(keys["B"]).options.linked_folder_path
        store.update(keys["A"], Changes(current, ProfileData()))
        store.close()
        store.import_profiles(sources)
        assert not store.load(keys["A"]).options.linked_folder_path
    assert not offline.exists()


def test_v25_upgrade_then_explicit_import_respects_local_links_and_unlinks(tmp_path: Path) -> None:
    database = tmp_path / "solin.sqlite3"
    source = LegacyProfile("a", "A", None, linked_folder_path=str(tmp_path / "legacy"))
    sources = (source, replace(source, key="b"), replace(source, key="c"))
    original = ProfileData(Options(video_quality=480))
    with closing(ProfileRepository(database)) as store:
        keys = [store.create(item.key, original) for item in sources]
        store.close()
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("ALTER TABLE profiles DROP COLUMN linked_folder_path")
            db.execute("DROP TABLE linked_documents")
            db.execute("PRAGMA user_version = 25")
            db.executemany(
                "INSERT INTO legacy_profiles VALUES (?, ?, 12)",
                [(s.source_id, key) for s, key in zip(sources, keys, strict=True)],
            )
        untouched, linked, unlinked = keys
        assert store.load(untouched) == original
        local = ProfileData(replace(original.options, linked_folder_path=str(tmp_path / "local")))
        store.update(linked, Changes(original, local))
        store.update(unlinked, Changes(original, local))
        store.update(unlinked, Changes(local, original))
        with closing(sqlite3.connect(database)) as db:
            db.execute("""CREATE TRIGGER reject BEFORE UPDATE ON legacy_profiles
                          BEGIN SELECT RAISE(ABORT, 'rejected'); END""")
            with pytest.raises(sqlite3.IntegrityError):
                store.import_profiles(sources)
            assert store.load(untouched) == original
            db.execute("DROP TRIGGER reject")
        store.import_profiles(sources)
        store.close()
        assert store.load(untouched).options == replace(
            original.options, linked_folder_path=source.linked_folder_path
        )
        assert store.load(linked) == local
        assert store.load(unlinked) == original


def test_folder_notifications_and_retry_preserve_newer_edits(tmp_path: Path) -> None:
    owner = QObject()
    prefs = Preferences(ProfileData(), owner)
    changed = QSignalSpy(prefs.linkedFolderPathChanged)
    path = str(tmp_path / "folder")
    prefs.setLinkedFolderPath(path)
    prefs.setLinkedFolderPath(path)
    prefs.setLinkedFolderPath("relative")
    prefs.setLinkedFolderPath(path + "\0")
    failed = prefs.take_changes()
    prefs.frozen = True
    prefs.setLinkedFolderPath("")
    assert changed.count() == 1
    assert prefs.linkedFolderPath == path
    prefs.frozen = False
    newer = str(tmp_path / "newer")
    prefs.setLinkedFolderPath(newer)
    prefs.restore(failed)
    assert changed.count() == 2
    with closing(ProfileRepository(tmp_path / "solin.sqlite3")) as store:
        key = store.create("One")
        store.update(key, Changes(ProfileData(), ProfileData(Options(theme=1))))
        store.update(key, prefs.take_changes())
        store.close()
        assert store.load(key).options == Options(theme=1, linked_folder_path=newer)
