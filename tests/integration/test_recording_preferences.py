"""Recording preferences only use disposable SQLite stores and opaque device identities."""

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest

from solin.features.profiles import schema
from solin.features.profiles.repository import ProfileRepository
from solin.features.scenes.operator_store import OperatorStore
from solin.features.scenes.store import SceneStore

DEFAULT_AUDIO = dict(mode="system_default", device_id="", display_name="")
DISABLED = DEFAULT_AUDIO | {"mode": "none"}
DEVICE = dict(mode="device", device_id="test-input", display_name="Áudio")
DEFAULTS = dict(microphone=DEFAULT_AUDIO, system_audio=DEFAULT_AUDIO, output_directory="", resolution=720)


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "preview.sqlite"
    with closing(ProfileRepository(path)) as profiles:
        return path, profiles.create("Hall")


def test_upgrade_from_v15_preserves_operator_and_does_not_seed_workspace(database):
    path, profile = database
    store = OperatorStore(path, profile)
    store.set_dock(2)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DROP TABLE scene_recording")
        db.execute("DROP TABLE recording_journal")
        db.execute("PRAGMA user_version=15")
    with closing(ProfileRepository(path)) as profiles:
        assert profiles.load_catalog() == {profile: "Hall"}
    assert store.load()["dock"] == 2
    config = store.recording()
    assert config == DEFAULTS
    config["microphone"]["mode"] = "none"
    assert config["system_audio"] == DEFAULT_AUDIO
    assert store.recording() == DEFAULTS
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (schema._VERSION,)
        assert not db.execute("SELECT 1 FROM scene_workspaces").fetchall()
        assert not db.execute("SELECT 1 FROM scene_recording").fetchall()


@pytest.mark.parametrize("resolution", [360, 540, 720, 1080])
def test_worker_round_trip_is_profile_scoped_and_independent_of_collections(database, tmp_path, resolution):
    path, profile = database
    store = OperatorStore(*database)
    folder = tmp_path / "Uncreated folder"
    config = dict(
        microphone=DEVICE, system_audio=DISABLED, output_directory=str(folder), resolution=resolution
    )
    with ThreadPoolExecutor(max_workers=1) as worker:
        assert worker.submit(store.set_recording, config).result() is None
    assert not folder.exists()
    scenes = SceneStore(path, profile, ("Default", "Media", "Camera"))
    before = scenes.execute("createCollection", {"name": "Another"})
    assert OperatorStore(*database).recording() == config
    changed = config | {"microphone": DISABLED, "system_audio": DEVICE}
    store.set_recording(changed)
    assert scenes.load() == before
    with closing(ProfileRepository(path)) as profiles:
        other = OperatorStore(path, profiles.create("Other"))
        assert other.recording() == DEFAULTS
        other.set_recording(config)
        assert store.recording() == changed
        profiles.remove(profile)
        assert store.recording() == DEFAULTS
        with pytest.raises(sqlite3.IntegrityError):
            store.set_recording(changed)
        assert other.recording() == config


@pytest.mark.parametrize(
    "invalid",
    [
        {},
        DEFAULTS | {"extra": True},
        DEFAULTS | {"resolution": True},
        DEFAULTS | {"resolution": 720.0},
        DEFAULTS | {"resolution": 480},
        DEFAULTS | {"microphone": DEVICE | {"device_id": "Default"}},
        DEFAULTS | {"output_directory": "relative"},
        DEFAULTS | {"microphone": None},
        DEFAULTS | {"microphone": DEFAULT_AUDIO | {"mode": "auto"}},
        DEFAULTS | {"system_audio": DEVICE | {"device_id": ""}},
        DEFAULTS | {"microphone": DEVICE | {"display_name": ""}},
        DEFAULTS | {"system_audio": DEVICE | {"mode": "none"}},
        DEFAULTS | {"microphone": DEFAULT_AUDIO | {"device_id": "stale"}},
        DEFAULTS | {"system_audio": DEVICE | {"device_id": "x" * 1025}},
        DEFAULTS | {"microphone": DEVICE | {"display_name": "x" * 513}},
        DEFAULTS | {"system_audio": DEVICE | {"display_name": "name\x7f"}},
        DEFAULTS | {"microphone": DEVICE | {"extra": "x"}},
    ],
)
def test_invalid_write_keeps_last_committed_preferences(database, invalid):
    store = OperatorStore(*database)
    saved = DEFAULTS | {"resolution": 360}
    store.set_recording(saved)
    with pytest.raises(ValueError):
        store.set_recording(invalid)
    assert store.recording() == saved


def test_corrupt_config_does_not_silently_enable_default_audio_or_block_other_preferences(database):
    store = OperatorStore(*database)
    store.set_dock(1)
    with closing(sqlite3.connect(database[0])) as db, db:
        db.execute(
            "INSERT INTO scene_recording VALUES (?, ?)", (database[1], json.dumps({"resolution": 720}))
        )
    with pytest.raises(ValueError):
        store.recording()
    assert store.load()["dock"] == 1
    store.set_recording(DEFAULTS)
    assert store.recording() == DEFAULTS
