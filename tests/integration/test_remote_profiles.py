"""Remote configuration follows the same transactional lifetime as its desktop profile."""

import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pytest
from PySide6.QtCore import QObject, QSettings
from PySide6.QtTest import QSignalSpy

from solin.core.remote_control.security import (
    RemoteControlCredentialsStore,
    ScryptParameters,
    ScryptPasswordHasher,
)
from solin.core.remote_control.settings import (
    NetworkInterfaceSelection,
    RemoteControlSettingsSnapshot,
    validate_remote_profile_code,
)
from solin.features.profiles import legacy
from solin.features.profiles.legacy import LegacyProfile, LegacySource
from solin.features.profiles.model import Changes
from solin.features.profiles.preferences import Preferences
from solin.features.profiles.repository import ProfileRepository
from solin.features.profiles.worker import Command, StorageWorker, execute
from tests.support.qt import dispose


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "solin.sqlite3"


@pytest.fixture
def repository(path):
    with closing(ProfileRepository(path)) as repository:
        yield repository


@pytest.fixture
def access() -> RemoteControlSettingsSnapshot:
    store = RemoteControlCredentialsStore(password_hasher=ScryptPasswordHasher(ScryptParameters(n=1024)))
    return RemoteControlSettingsSnapshot(
        enabled=True,
        media_enabled=True,
        timer_enabled=True,
        onboarding_seen=True,
        location_name="Hall",
        network_selection=NetworkInterfaceSelection.create("adapter", "10.1.2.3"),
        media_credentials=store.create_record("media.op", "media-password"),
        timer_credentials=store.create_record("timer.op", "timer-password"),
    )


def test_created_profile_publishes_its_durable_address_and_only_saves_verifiers(repository, path, access):
    access = replace(access, internet=True)
    result = execute(repository, Command("create", name="Hall"))
    owner = QObject()
    try:
        prefs = Preferences(result.values, owner)
        validate_remote_profile_code(prefs.remote_code)
        changed = QSignalSpy(prefs.changed)
        remote = QSignalSpy(prefs.remoteChanged)
        assert prefs.set_remote(access)
        assert not prefs.set_remote(access)
        prefs.frozen = True
        assert not prefs.set_remote(RemoteControlSettingsSnapshot())
        assert (changed.count(), remote.count()) == (1, 1)
        repository.update(result.selected, prefs.take_changes())
    finally:
        dispose(owner)
    other = repository.create("Other")
    repository.rename(result.selected, "Renamed")
    repository.close()
    assert b"media-password" not in path.read_bytes()
    assert b"timer-password" not in path.read_bytes()
    reopened = repository.load(result.selected)
    assert reopened.remote_code == result.values.remote_code
    assert reopened.remote == access
    assert repository.load(other).remote == RemoteControlSettingsSnapshot()
    assert repository.load(other).remote_code != reopened.remote_code
    cleared = replace(reopened, remote=replace(access, media_credentials=None, network_selection=None))
    repository.update(result.selected, Changes(reopened, cleared))
    assert repository.load(result.selected).remote == cleared.remote


def test_stale_edit_cannot_restore_old_credentials_or_partially_commit(repository, access):
    key = repository.create("Hall")
    before = repository.load(key)
    active = replace(before, remote=access)
    repository.update(key, Changes(before, active))
    cleared = replace(active, remote=replace(access, timer_credentials=None))
    repository.update(key, Changes(active, cleared))
    edited = replace(active, remote=replace(access, enabled=False), options=replace(active.options, theme=1))
    with pytest.raises(ValueError):
        repository.update(key, Changes(active, edited))
    assert repository.load(key) == cleared


def test_v27_upgrade_and_revision_15_retry_keep_local_access_and_retire_displaced_addresses(
    repository, path, access
):
    a = repository.create("A")
    b = repository.create("B")
    first = LegacyProfile("a", "A", None, remote=access, remote_code="2AXY")
    second = replace(first, key="b", name="B", remote_code="3AXY")
    repository.close()
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DROP TABLE remote_preferences")
        db.execute("DROP TABLE remote_codes")
        db.execute("PRAGMA user_version = 27")
        db.executemany(
            "INSERT INTO legacy_profiles VALUES (?, ?, 14)", [(first.source_id, a), (second.source_id, b)]
        )
    with patch("solin.features.profiles.remote.secrets.randbelow", return_value=0):
        original = repository.load(a)
    local = repository.load(b)
    assert original.remote_code != local.remote_code
    changed = replace(local, remote=replace(access, enabled=False))
    repository.update(b, Changes(local, changed))
    repository.update(b, Changes(changed, local))
    with closing(sqlite3.connect(path)) as db:
        db.execute("""CREATE TRIGGER reject BEFORE UPDATE ON legacy_profiles
                      BEGIN SELECT RAISE(ABORT, 'rejected'); END""")
        with pytest.raises(sqlite3.IntegrityError):
            repository.import_profiles((first, second))
        assert repository.load(a).remote_code == original.remote_code
        assert repository.load(a).remote == original.remote
        db.execute("DROP TRIGGER reject")
    repository.import_profiles((first, second))
    assert repository.load(a).remote == access
    assert repository.load(a).remote_code == first.remote_code
    assert repository.load(b).remote == local.remote
    assert repository.load(b).remote_code == local.remote_code
    repository.remove(a)
    repository.import_profiles((first, second, replace(first, key="replacement")))
    assert a not in repository.load_catalog()
    (replacement,) = set(repository.load_catalog()) - {b}
    assert repository.load(replacement).remote_code != first.remote_code
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT 1 FROM remote_preferences WHERE profile_id=?", (a,)).fetchone() is None
        retired = {code for (code,) in db.execute("SELECT code FROM remote_codes WHERE profile_id IS NULL")}
        assert {first.remote_code, original.remote_code} <= retired


def test_import_reads_app_settings_and_registry_once_without_writing_source(repository, path, access):
    registry = path.with_name("profiles.json")
    registry.write_text(
        json.dumps(
            {
                "profiles": [
                    {"id": "east", "name": "East", "remote_code": "3AXY"},
                    {"id": "west", "name": "West"},
                ],
                "retired_remote_codes": ["2222"],
            }
        ),
        encoding="utf-8",
    )

    def settings(organization: str, application: str) -> QSettings:
        return QSettings(str(path.with_name(f"{organization}.{application}.ini")), QSettings.Format.IniFormat)

    app = settings("Solin_east", "App")
    for name, value in {
        "enabled": "true",
        "timer_enabled": 1,
        "media_enabled": True,
        "onboarding_seen": "1",
        "location_name": " Hall ",
        "network_selection": access.network_selection.serialize(),
        "media_credentials": access.media_credentials.serialize(),
        "timer_credentials": access.timer_credentials.serialize(),
    }.items():
        app.setValue(f"remote_control/{name}", value)
    app.sync()
    original = Path(app.fileName()).read_bytes()
    with patch.object(legacy, "QSettings", side_effect=settings):
        source = LegacySource(lambda: registry, legacy._QtPreferences()).read()
    with patch("solin.features.profiles.remote.secrets.randbelow", return_value=0):
        repository.import_profiles(source)
    profiles = {name: key for key, name in repository.load_catalog().items()}
    east = repository.load(profiles["East"])
    west = repository.load(profiles["West"])
    assert east.remote_code == "3AXY"
    assert east.remote == access
    assert RemoteControlCredentialsStore(east.remote.media_credentials).authenticate(
        "media.op", "media-password"
    )
    assert west.remote_code not in ("2222", "3AXY")
    assert west.remote == RemoteControlSettingsSnapshot()
    repository.update(profiles["East"], Changes(east, replace(east, remote=west.remote)))
    repository.import_profiles(source)
    assert repository.load(profiles["East"]).remote == west.remote
    assert Path(app.fileName()).read_bytes() == original


def test_corrupt_remote_values_fail_closed_without_disabling_the_other_scope(repository, path, access):
    registry = path.with_name("profiles.json")
    registry.write_text('{"profiles":[{"id":"east","name":"East"}]}', encoding="utf-8")
    source = LegacySource(
        lambda: registry,
        lambda *_: {
            "remote_control/enabled": "false",
            "remote_control/location_name": "too many characters",
            "remote_control/media_credentials": "not a record",
            "remote_control/timer_credentials": access.timer_credentials.serialize(),
            "remote_control/network_selection": '{"version":1,"interface_identifier":"a","ipv4_address":"8.8.8.8"}',
        },
    )
    owner = QObject()
    worker = StorageWorker(path, owner, legacy=source)
    worker.start()
    try:
        result = worker.submit(Command("start")).result(timeout=5)
    finally:
        worker.finish()
        dispose(owner)
    assert not result.error
    key = result.selected
    assert result.values.remote == RemoteControlSettingsSnapshot(timer_credentials=access.timer_credentials)
    assert repository.load(key).remote == result.values.remote
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE remote_preferences SET timer_credentials = 'corrupt'")
    assert repository.load(key).remote.timer_credentials is None


@pytest.mark.parametrize("code", ["B123", "2222", "2AXY"])
def test_ambiguous_or_invalid_source_addresses_reject_the_registry(path, code):
    registry = path.with_name("profiles.json")
    registry.write_text(
        json.dumps(
            {
                "profiles": [
                    {"id": "a", "name": "A", "remote_code": "2AXY"},
                    {"id": "b", "name": "B", "remote_code": code},
                ],
                "retired_remote_codes": ["2222"],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError):
        LegacySource(lambda: registry, lambda *_: {}).read()
