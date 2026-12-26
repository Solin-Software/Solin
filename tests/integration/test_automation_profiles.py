"""Profile automation and OBS import, vault lifecycle and concurrent writes."""

import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest

from solin.core.cameras import vault
from solin.features.automations.model import Automation, Binding, Rule
from solin.features.obs.model import ObsSettings
from solin.features.profiles.legacy import LegacyProfile, LegacySource
from solin.features.profiles.model import Changes, Options, ProfileData
from solin.features.profiles.repository import ProfileRepository


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "solin.sqlite3"


@pytest.fixture
def store(path: Path) -> Iterator[ProfileRepository]:
    with closing(ProfileRepository(path)) as repository:
        yield repository


@pytest.fixture(autouse=True)
def secrets(monkeypatch: pytest.MonkeyPatch) -> dict[tuple[str, str], str]:
    values = {}
    backend = Mock()
    backend.set_password.side_effect = lambda service, ref, value: values.update({(service, ref): value})
    backend.get_password.side_effect = lambda service, ref: values.get((service, ref))
    backend.delete_password.side_effect = lambda service, ref: values.pop((service, ref), None)
    monkeypatch.setattr(vault, "_backend", lambda: backend)
    return values


@pytest.fixture
def source(tmp_path: Path) -> LegacyProfile:
    registry = tmp_path / "profiles.json"
    registry.write_text('{"profiles":[{"id":"a","name":"East","created_at":1}]}', encoding="utf-8")
    data = {
        "control_keys/background": "false",
        "control_keys/shortcuts": json.dumps(
            [
                {"id": "next", "action": "media.next", "sequence": "gamepad:button:3"},
                {"id": "prev", "action": "media.previous", "sequence": "gamepad:button:3", "enabled": False},
            ]
        ),
        "auto_keys/enabled": 1,
        "auto_keys/actions": json.dumps(
            [
                {
                    "id": "a",
                    "event": "video_ended",
                    "kind": "usb_relay",
                    "relay_on": True,
                    "relay_port": "COM4",
                },
                {"id": "b", "event": "media_started", "sequence": "Alt+F3", "enabled": False},
            ]
        ),
        "obs/enabled": True,
        "obs/port": "4456",
        "obs/password": "private-value",
        "obs/default_scene": "Idle",
        "obs/media_window_scene": "Media",
    }
    return LegacySource(lambda: registry, lambda *_: data).read()[0]


def test_explicit_import_once_and_delete(store, source, path, secrets):
    assert "private-value" not in repr(source)
    store.import_profiles((source,))
    (key,) = store.load_catalog()
    store.close()
    data = store.load(key)
    assert data.automation == Automation(
        (
            Binding("next", "media.next", "gamepad:button:3"),
            Binding("prev", "media.previous", "gamepad:button:3", False),
        ),
        (
            Rule("a", "video_ended", "", True, "usb_relay", True, "COM4"),
            Rule("b", "media_started", "Alt+F3", False),
        ),
        background=False,
        enabled=True,
    )
    assert data.obs == ObsSettings(True, 4456, "private-value", "Idle", "Media")
    assert len(secrets) == 1
    assert "private-value" not in repr(data)
    assert b"private-value" not in path.read_bytes()

    cleared = replace(data, automation=Automation())
    store.update(key, Changes(data, cleared))
    store.import_profiles((source,))
    assert store.load(key) == cleared
    assert len(secrets) == 1
    store.remove(key)
    store.import_profiles((source,))
    assert not store.load_catalog() and not secrets


@pytest.mark.parametrize("incoming", [True, False])
def test_revision_18_imports_only_untouched_groups(store, path, source, secrets, incoming):
    key = store.create("East")
    controls = Automation(background=False) if incoming else Automation(enabled=True)
    local = ProfileData(automation=controls, obs=ObsSettings(port=4444))
    store.update(key, Changes(ProfileData(), local))
    store.update(key, Changes(local, ProfileData()))
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("INSERT INTO legacy_profiles VALUES(?,?,17)", (source.source_id, key))
    store.import_profiles((source,))
    data = store.load(key)
    assert data.obs == ObsSettings() and not secrets
    assert bool(data.automation.bindings) is not incoming
    assert data.automation.background is incoming
    assert bool(data.automation.rules) is incoming
    assert data.automation.enabled is incoming


def test_failed_import_releases_staged_secret_and_retries(store, path, source, secrets, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(vault, "store", lambda *_: False)
        with pytest.raises(ValueError):
            store.import_profiles((source,))
    assert not store.load_catalog()
    with closing(sqlite3.connect(path)) as db:
        db.execute("""CREATE TRIGGER failure BEFORE INSERT ON legacy_profiles
            BEGIN SELECT RAISE(FAIL,'import failed'); END""")
        with pytest.raises(sqlite3.IntegrityError):
            store.import_profiles((source,))
        assert not secrets and not store.load_catalog()
        db.execute("DROP TRIGGER failure")
    store.import_profiles((source,))
    assert len(store.load_catalog()) == len(secrets) == 1


def test_obs_rotation_rollback_stale_edits_and_clear(store, path, secrets):
    initial = ProfileData(obs=ObsSettings(True, password="secret"))
    key = store.create("East", initial)
    other = store.create("West", initial)
    original = secrets.copy()
    assert len(original) == 2
    changed = replace(initial, options=Options(theme=2), obs=replace(initial.obs, password="new"))
    with closing(sqlite3.connect(path)) as db:
        db.execute("""CREATE TRIGGER failure BEFORE UPDATE ON obs_preferences
            BEGIN SELECT RAISE(FAIL,'save failed'); END""")
        with pytest.raises(sqlite3.IntegrityError):
            store.update(key, Changes(initial, changed))
        assert secrets == original and store.load(key) == initial
        db.execute("DROP TRIGGER failure")
    store.update(key, Changes(initial, changed))
    assert len(secrets) == 2
    with pytest.raises(ValueError):
        store.update(key, Changes(initial, ProfileData()))
    assert store.load(key) == changed
    store.update(key, Changes(changed, ProfileData()))
    assert len(secrets) == 1 and store.load(other) == initial


def test_obs_dock_upgrade_preserves_connection_and_remembers_placement(path, secrets):
    initial = ProfileData(obs=ObsSettings(True, password="secret", media_scene="Media"))
    with closing(ProfileRepository(path)) as store:
        key = store.create("East", initial)
    original = secrets.copy()
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("ALTER TABLE obs_preferences DROP COLUMN dock")
        db.execute("PRAGMA user_version=33")
    pinned = replace(initial, obs=replace(initial.obs, dock=2))
    with closing(ProfileRepository(path)) as store:
        assert store.load(key) == initial
        store.update(key, Changes(initial, pinned))
    with closing(ProfileRepository(path)) as store:
        assert store.load(key) == pinned
    assert secrets == original


def test_obs_thumbnails_upgrade_and_profile_isolation(path, secrets):
    initial = ProfileData(obs=ObsSettings(True, password="secret", dock=2))
    with closing(ProfileRepository(path)) as store:
        key = store.create("East", initial)
        other = store.create("West", initial)
    original = secrets.copy()
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("ALTER TABLE obs_preferences DROP COLUMN thumbnails")
        db.execute("PRAGMA user_version=42")
    compact = replace(initial, obs=replace(initial.obs, thumbnails=False))
    with closing(ProfileRepository(path)) as store:
        assert store.load(key) == initial and initial.obs.thumbnails
        store.update(key, Changes(initial, compact))
    with closing(ProfileRepository(path)) as store:
        assert store.load(key) == compact and store.load(other) == initial
    assert secrets == original


def test_missing_password_disables_obs_without_erasing_credentials(store, secrets):
    initial = ProfileData(obs=ObsSettings(True, password="secret"))
    key = store.create("East", initial)
    original = secrets.copy()
    secrets.clear()
    locked = store.load(key)
    assert not locked.obs.enabled
    with pytest.raises(ValueError):
        store.update(key, Changes(locked, replace(locked, obs=ObsSettings(True))))
    secrets.update(original)
    assert store.load(key) == initial


def test_concurrent_relay_and_trigger_conflicts_roll_back_the_entire_batch(store):
    key = store.create("East")
    controls = Automation(
        (Binding("a", "media.next", "F3"),),
        (Rule("one", "media_started", "", True, "usb_relay", True, "COM2"),),
    )
    stored = ProfileData(automation=controls)
    store.update(key, Changes(ProfileData(), stored))
    for edit in (
        Automation(bindings=(Binding("b", "media.up", "F3"),)),
        Automation(rules=(Rule("two", "media_started", "", True, "usb_relay", False, "COM2"),)),
    ):
        with pytest.raises(sqlite3.IntegrityError):
            store.update(key, Changes(ProfileData(), ProfileData(options=Options(theme=2), automation=edit)))
        assert store.load(key) == stored
