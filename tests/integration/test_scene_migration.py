"""Exercise scene imports with disposable file-based profiles."""

import json
import sqlite3
from contextlib import closing
from hashlib import sha256
from pathlib import Path

import pytest

from solin.core.cameras import vault
from solin.core.releases import runtime
from solin.features.profiles import repository as profile_repository
from solin.features.profiles.legacy import LegacySource
from solin.features.profiles.repository import ProfileRepository
from solin.features.scenes.operator_store import OperatorStore, default_recording
from solin.features.scenes.store import SceneStore

NAMES = ("Default", "Media", "Camera")
STREAM = "ptz-" + "1" * 32
CONTROL = "ptz-" + "2" * 32


def write(path: Path, record: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record), encoding="utf-8")


def document(key: str):
    return {
        "schema_version": 14,
        "document_id": key,
        "revision": 3,
        "sources": [
            {"id": "screen", "type": "solin_content", "configuration": {"mode": "presentation"}},
            {"id": "nested", "type": "scene_reference", "configuration": {"target_scene_id": "slide"}},
            {"id": "solin.source.no-signal", "type": "color", "configuration": {"color": "#000000FF"}},
        ],
        "scenes": [
            {
                "id": "slide",
                "name": "Slides",
                "layers": [{"id": "image", "name": "Slides", "source_id": "screen"}],
            },
            {
                "id": "pip",
                "name": "Program",
                "part": True,
                "layers": [{"id": "bg", "name": "Background", "source_id": "nested"}],
            },
        ],
        "transition_policy": {
            "default": {"kind": "merge", "duration_ms": 750},
            "overrides": {"pip": {"kind": "cut", "duration_ms": 0}},
        },
        "automation": [
            {
                "bus_id": bus,
                "assignments": dict.fromkeys(
                    ("image", "video", "timer", "browser", "external_stream"), "slide"
                ),
            }
            for bus in ("media_windows", "virtual_camera")
        ],
        "camera_presets": [],
    }


@pytest.fixture
def source(tmp_path):
    registry = tmp_path / "profiles.json"
    write(registry, {"profiles": [{"id": "hall", "name": "Hall"}]})
    root = tmp_path / "profiles/hall"
    write(
        root / "scene_profiles.json",
        {
            "schema_version": 3,
            "revision": 2,
            "active_collection_id": "second",
            "pending_collection_id": "first",
            "collections": [
                {"id": "first", "name": "North", "recording": default_recording()},
                {"id": "second", "name": "South", "recording": default_recording()},
            ],
        },
    )
    write(root / "scene_profiles/first.json", document("one"))
    write(root / "scene_profiles/second.json", document("two"))
    write(
        root / "scenes_runtime.json",
        {
            "schema_version": 4,
            "states": [
                {
                    "schema_version": 4,
                    "document_id": "two",
                    "revision": 1,
                    "outputs": [
                        {"bus_id": "media_windows", "mode": "manual", "base_scene_id": "pip"},
                        {
                            "bus_id": "virtual_camera",
                            "mode": "auto",
                            "base_scene_id": "slide",
                            "enabled": True,
                        },
                    ],
                }
            ],
        },
    )
    return LegacySource(lambda: registry, lambda *_: {})


@pytest.fixture
def profiles(tmp_path):
    with closing(ProfileRepository(tmp_path / "preview.sqlite")) as repository:
        yield repository


def scene_store(tmp_path, profile):
    return SceneStore(tmp_path / "preview.sqlite", profile, NAMES)


@pytest.mark.parametrize("version", [1, 2, 3])
def test_only_committed_active_recording_becomes_profile_wide(tmp_path, profiles, source, version):
    path = tmp_path / "profiles/hall/scene_profiles.json"
    catalog = json.loads(path.read_text())
    catalog["schema_version"] = version
    for entry in catalog["collections"]:
        if version == 1:
            del entry["recording"]
        else:
            config = entry["recording"]
            config["microphone"] = dict(mode="none", device_id="", display_name="")
            config["output_directory"] = str(tmp_path / entry["id"])
            if version == 2:
                del config["resolution"]
            else:
                config["resolution"] = 1080
    write(path, catalog)
    original = path.read_bytes()
    profiles.import_profiles(source.read())
    (profile,) = profiles.load_catalog()
    store = OperatorStore(tmp_path / "preview.sqlite", profile)
    expected = default_recording() | catalog["collections"][1].get("recording", {})
    assert store.recording() == expected
    scene_store(tmp_path, profile).execute("activateCollection", {"id": "first"})
    assert store.recording() == expected
    assert path.read_bytes() == original


def test_revision_seven_import_only_reads_catalog_and_commits_with_marker(tmp_path, profiles, source):
    path = tmp_path / "preview.sqlite"
    profile = profiles.create("Local")
    operator = OperatorStore(path, profile)
    root = tmp_path / "profiles/hall"
    catalog = json.loads((root / "scene_profiles.json").read_text())
    config = catalog["collections"][1]["recording"]
    config["resolution"] = 540
    write(root / "scene_profiles.json", catalog)
    write(root / "scene_profiles/second.json", {"schema_version": 999})
    batch = source.read()
    with closing(sqlite3.connect(path)) as db:
        db.execute("INSERT INTO legacy_profiles VALUES (?, ?, 7)", (batch[0].source_id, profile))
        db.commit()
        db.execute("""CREATE TRIGGER reject BEFORE UPDATE ON legacy_profiles
                      BEGIN SELECT RAISE(ABORT, 'rejected'); END""")
        with pytest.raises(sqlite3.IntegrityError):
            profiles.import_profiles(batch)
        assert operator.recording() == default_recording()
        assert db.execute("SELECT revision FROM legacy_profiles").fetchone() == (7,)
        db.execute("DROP TRIGGER reject")
        profiles.import_profiles(batch)
        assert operator.recording() == config
        assert db.execute("SELECT revision FROM legacy_profiles").fetchone() == (
            profile_repository._IMPORT_REVISION,
        )
        assert not db.execute("SELECT 1 FROM scene_workspaces").fetchall()
    operator.set_recording(default_recording())
    write(root / "scene_profiles.json", {"schema_version": 999})
    profiles.import_profiles(batch)
    assert operator.recording() == default_recording()


@pytest.mark.parametrize("concurrent", [False, True])
def test_explicit_local_recording_defaults_win_over_legacy(
    tmp_path, profiles, source, monkeypatch, concurrent
):
    path = tmp_path / "preview.sqlite"
    profile = profiles.create("Local")
    operator = OperatorStore(path, profile)
    batch = source.read()
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("INSERT INTO legacy_profiles VALUES (?, ?, 7)", (batch[0].source_id, profile))
    catalog_path = tmp_path / "profiles/hall/scene_profiles.json"
    catalog = json.loads(catalog_path.read_text())
    catalog["collections"][1]["recording"]["resolution"] = 360
    write(catalog_path, catalog)
    if concurrent:
        read = profile_repository.read_scene_source

        def save_during_import(root):
            staged = read(root)
            operator.set_recording(default_recording())
            return staged

        monkeypatch.setattr(profile_repository, "read_scene_source", save_during_import)
    else:
        operator.set_recording(default_recording())
    profiles.import_profiles(batch)
    assert operator.recording() == default_recording()
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT revision FROM legacy_profiles").fetchone() == (
            profile_repository._IMPORT_REVISION,
        )


def test_collection_order_routing_and_nested_sources_survive_reopening(tmp_path, source, profiles):
    before = {path: path.read_bytes() for path in tmp_path.rglob("*.json")}
    profiles.import_profiles(source.read())
    (profile,) = profiles.load_catalog()
    profiles.close()
    store = scene_store(tmp_path, profile)
    doc = store.load()
    assert doc["programId"] == "slide" and doc["programEnabled"]
    assert [entry["id"] for entry in doc["collections"]] == ["first", "second"]
    assert doc["collectionId"] == "second"
    assert not doc["automatic"] and doc["baseId"] == "pip" and doc["mediaId"] == "slide"
    slide, pip = doc["scenes"]
    assert slide["layers"][0]["sourceId"] == "content"
    assert pip["layers"][0]["sourceId"] == "slide" and pip["part"]
    assert pip["transition"] == {"kind": "cut", "duration": 0}
    assert doc["transition"] == {"kind": "merge", "duration": 750}
    first = store.execute("activateCollection", {"id": "first"})
    assert first["baseId"] == "slide" and not first["programEnabled"]
    assert {path: path.read_bytes() for path in tmp_path.rglob("*.json")} == before


@pytest.mark.parametrize("runtime", [False, True])
def test_beta_defaults_and_manual_program_restore(tmp_path, source, profiles, runtime):
    root = tmp_path / "profiles/hall"
    raw = document("two")
    raw["schema_version"] = 11
    raw["outputs"] = [
        dict(bus_id="media_windows", default_scene_id="slide"),
        dict(bus_id="virtual_camera", default_scene_id="pip", start_with_solin=True),
    ]
    write(root / "scene_profiles/second.json", raw)
    path = root / "scenes_runtime.json"
    if runtime:
        write(
            path,
            dict(
                document_id="two",
                schema_version=3,
                revision=1,
                outputs=[
                    dict(bus_id="media_windows", mode="manual", manual_scene_id="pip"),
                    dict(bus_id="virtual_camera", mode="manual", manual_scene_id="slide", enabled=False),
                ],
            ),
        )
    else:
        path.unlink()
    profiles.import_profiles(source.read())
    (profile,) = profiles.load_catalog()
    assert OperatorStore(tmp_path / "preview.sqlite", profile).enabled() is not runtime
    doc = scene_store(tmp_path, profile).load()
    assert (doc["baseId"], doc["programId"]) == (("pip", "slide") if runtime else ("slide", "pip"))
    assert doc["programEnabled"] is not runtime


class Keyring:
    def __init__(self):
        self.values = {}
        self.service = "Solin.PTZ." + sha256(b"hall").hexdigest()[:32]
        for ref, password in ((STREAM, "stream-secret"), (CONTROL, "control-secret")):
            self.values[self.service, ref] = json.dumps(
                {"schema_version": 1, "username": "private-login", "password": password}
            )

    def get_password(self, service, ref):
        return self.values.get((service, ref))

    def set_password(self, service, ref, value):
        assert service != self.service
        self.values[service, ref] = value

    def delete_password(self, service, ref):
        assert service != self.service
        self.values.pop((service, ref), None)


@pytest.fixture(autouse=True)
def keyring(monkeypatch):
    backend = Keyring()
    monkeypatch.setattr(vault, "_backend", lambda: backend)
    return backend


@pytest.fixture
def cameras(tmp_path, source):
    root = tmp_path / "profiles/hall"
    stream = {
        "id": "stream",
        "type": "rtsp_camera",
        "name": "Stage",
        "credential_ref": STREAM,
        "configuration": {
            "uri": "rtsp://camera.invalid/primary",
            "latency_ms": 420,
            "transport": "udp",
            "ptz_binding": {
                "protocol": "onvif",
                "endpoint": "https://camera.invalid/device",
                "profile_token": "main",
                "credential_ref": CONTROL,
            },
        },
    }
    local = {
        "id": "usb",
        "type": "local_camera",
        "name": "Local",
        "configuration": {
            "device_id": "fake-device",
            "width": 1280,
            "height": 720,
            "fps_numerator": 30000,
            "fps_denominator": 1001,
            "media_type": "video/x-raw",
            "pixel_format": "NV12",
            "native_format": "native",
            "ptz_binding": {
                "protocol": "visca_serial",
                "device_id": "fake-port",
                "baud_rate": 38400,
                "camera_address": 3,
            },
        },
    }
    other = {
        "id": "remote",
        "type": "rtsp_camera",
        "name": "Balcony",
        "configuration": {
            "uri": "rtsp://camera.invalid/other",
            "ptz_binding": {
                "protocol": "visca_ip",
                "host": "camera.invalid",
                "transport": "tcp",
                "port": 4523,
            },
        },
    }
    resources = {
        "schema_version": 3,
        "revision": 5,
        "cameras": [local, stream, other],
        "camera_presets": [
            {"id": "first", "name": "Lectern", "camera_source_id": "stream", "remote_token": "wide"},
            {
                "id": "near",
                "name": "Close",
                "camera_source_id": "stream",
                "position": {"pan": 0.5, "tilt": -0.3, "zoom": 0.4},
            },
            {"id": "wide", "name": "Wide", "camera_source_id": "usb", "remote_token": "5"},
        ],
    }
    write(root / "scene_resources.json", resources)
    doc = document("two")
    doc["sources"].extend({"id": key, "type": "camera_ref", "enabled": True} for key in ("stream", "usb"))
    doc["scenes"][1]["entry_actions"] = [
        {"type": "recall_ptz_preset", "preset_id": "near", "timeout_ms": 2300, "on_timeout": "take_anyway"},
        {"type": "recall_ptz_preset", "preset_id": "wide", "timeout_ms": 4000, "on_timeout": "keep_current"},
    ]
    doc["scenes"][1]["layers"].append(
        {
            "id": "inset",
            "name": "Inset",
            "source_id": "stream",
            "locked": True,
            "mirror_x": True,
            "rect": {"x": 0.1, "y": 0.2, "width": 0.3, "height": 0.4},
            "rotation_degrees": 45,
            "fit_mode": "cover",
            "crop": {"left": 0.25, "right": 0.2, "top": 0, "bottom": 0},
        }
    )
    write(root / "scene_profiles/second.json", doc)
    return source.read()


def test_camera_credentials_are_isolated_between_source_and_packaged_workers(monkeypatch):
    ref = "1" * 32
    monkeypatch.setattr(runtime, "is_packaged", lambda: True)
    assert vault.store("hall", ref, "camera", "installed")
    monkeypatch.setattr(runtime, "is_packaged", lambda: False)
    assert vault.resolve("hall", ref) is None
    assert vault.store("hall", ref, "camera", "development")
    assert vault.resolve("hall", ref) == ("camera", "development")
    vault.discard("hall", ref)
    monkeypatch.setattr(runtime, "is_packaged", lambda: True)
    assert vault.resolve("hall", ref) == ("camera", "installed")


def test_shared_cameras_presets_actions_and_separate_vault_entries(tmp_path, cameras, profiles, keyring):
    profiles.import_profiles(cameras)
    (profile,) = profiles.load_catalog()
    store = scene_store(tmp_path, profile)
    doc = store.load()
    local, stream, other = doc["cameras"]
    assert local["mode"]["fpsNumerator"] == 30000 and local["mode"]["fpsDenominator"] == 1001
    assert local["mode"]["nativeFormat"] == "native"
    assert local["ptz"] == {
        "protocol": "visca_serial",
        "deviceId": "fake-port",
        "baudRate": 38400,
        "cameraAddress": 3,
    }
    assert other["ptz"] == {
        "protocol": "visca_ip",
        "host": "camera.invalid",
        "port": 4523,
        "transport": "tcp",
    }
    assert stream["transport"] == "udp" and stream["latency"] == 420
    assert stream["ptz"]["profileToken"] == "main"
    assert [p["id"] for p in stream["presets"]] == ["first", "near"]
    assert stream["presets"][1]["position"] == {"pan": 0.5, "tilt": -0.3, "zoom": 0.4}
    assert stream["presets"][0]["remoteToken"] == "wide"
    assert vault.resolve(profile, stream["credentialRef"]) == ("private-login", "stream-secret")
    assert vault.resolve(profile, stream["ptz"]["credentialRef"]) == ("private-login", "control-secret")
    pip = doc["scenes"][1]
    assert [layer["sourceId"] for layer in pip["layers"]] == ["slide", "stream"]
    inset = pip["layers"][1]
    assert inset["mirror"] and inset["locked"] and inset["fit"] == "cover"
    assert (inset["width"], inset["rotation"], inset["crop"]["left"]) == (0.3, 45, 0.25)
    assert pip["entryActions"] == [
        {"presetId": "near", "timeoutMs": 2300, "onTimeout": "take_anyway"},
        {"presetId": "wide", "timeoutMs": 4000, "onTimeout": "keep_current"},
    ]
    assert store.execute("activateCollection", {"id": "first"})["cameras"] == doc["cameras"]
    profiles.close()
    payload = (tmp_path / "preview.sqlite").read_bytes()
    for secret in ("private-login", "stream-secret", "control-secret", STREAM, CONTROL):
        assert secret.encode() not in payload
    assert len(keyring.values) == 4


@pytest.fixture
def revision_six(tmp_path, profiles, cameras, keyring):
    profiles.import_profiles(cameras)
    (profile,) = profiles.load_catalog()
    profiles.close()
    with closing(sqlite3.connect(tmp_path / "preview.sqlite")) as db, db:
        db.execute("DROP TABLE scene_recording")
        db.execute("DROP TABLE recording_journal")
        db.execute("DROP TABLE scene_operator")
        db.execute("PRAGMA user_version=14")
        db.execute("UPDATE legacy_profiles SET revision=6")
        db.execute("""UPDATE scene_collections SET document=json_remove(
            document, '$.programId', '$.programEnabled', '$.scenes[1].part')""")
    keyring.values.clear()
    assert profiles.load_catalog() == {profile: "Hall"}
    return profile


def test_revision_six_supplements_only_missing_choices_and_matching_scenes(
    tmp_path, profiles, cameras, revision_six, keyring
):
    path = tmp_path / "preview.sqlite"
    operator = OperatorStore(path, revision_six)
    assert not operator.enabled()
    store = scene_store(tmp_path, revision_six)
    old = store.load()
    assert old["programId"] == "pip" and not old["programEnabled"]
    store.execute("renameScene", dict(id="pip", name="Edited"))
    store.execute("moveScene", dict(id="pip", index=0))
    store.execute("setAutomatic", dict(enabled=True))
    store.execute("activateCollection", dict(id="first"))
    store.execute("setPart", dict(id="pip", enabled=True))
    store.execute("setPart", dict(id="pip", enabled=False))
    store.execute("setRoutes", dict(baseId="pip", programId="slide"))
    first = store.execute("setProgramEnabled", dict(enabled=True))
    before = {path: path.read_bytes() for path in tmp_path.rglob("*.json")}
    profiles.import_profiles(cameras)
    assert keyring.values == {}
    with pytest.raises(ValueError, match="^conflict$"):
        store.execute("renameScene", dict(id="pip", name="Stale edit"))
    updated = store.load()
    assert updated == first | {"revision": first["revision"] + 1}
    second = store.execute("activateCollection", dict(id="second"))
    assert second["automatic"] and second["baseId"] == "pip"
    assert second["programId"] == "slide" and operator.enabled()
    assert second["cameras"] == old["cameras"]
    assert second["scenes"][0] == old["scenes"][1] | {"name": "Edited", "part": True}
    assert before == {path: path.read_bytes() for path in tmp_path.rglob("*.json")}
    disabled = store.execute("setProgramEnabled", dict(enabled=False))
    profiles.import_profiles(cameras)
    assert store.load() == disabled


def test_revision_six_explicit_local_defaults_win_over_different_runtime(
    profiles, tmp_path, cameras, revision_six
):
    store = scene_store(tmp_path, revision_six)
    store.execute("setProgramEnabled", dict(enabled=True))
    store.execute("setProgramEnabled", dict(enabled=False))
    store.execute("setRoutes", dict(baseId="slide", programId="pip"))
    profiles.import_profiles(cameras)
    doc = store.load()
    assert doc["baseId"] == "slide" and doc["programId"] == "pip"
    assert not doc["programEnabled"]


def test_concurrent_scene_edit_wins_over_staged_supplement(
    tmp_path, profiles, cameras, revision_six, monkeypatch
):
    store = scene_store(tmp_path, revision_six)
    prepare = profile_repository.prepare_supplement

    def concurrent_edit(db, source, profile):
        staged = prepare(db, source, profile)
        store.execute("renameScene", dict(id="slide", name="Live edit"))
        return staged

    with monkeypatch.context() as patch:
        patch.setattr(profile_repository, "prepare_supplement", concurrent_edit)
        with pytest.raises(ValueError):
            profiles.import_profiles(cameras)
    edited = store.load()
    assert not edited["programEnabled"] and edited["scenes"][0]["name"] == "Live edit"
    profiles.import_profiles(cameras)
    saved = store.load()
    assert saved["programEnabled"] and saved["scenes"][0] == edited["scenes"][0]


def test_revision_six_deleted_target_and_failed_supplement_do_not_enable_program(
    tmp_path, profiles, cameras, revision_six
):
    store = scene_store(tmp_path, revision_six)
    before = store.execute("deleteScene", dict(id="slide", replacementId=""))
    with closing(sqlite3.connect(tmp_path / "preview.sqlite")) as db, db:
        db.execute("""CREATE TRIGGER reject BEFORE UPDATE ON legacy_profiles
                      BEGIN SELECT RAISE(ABORT, 'rejected'); END""")
        with pytest.raises(sqlite3.IntegrityError):
            profiles.import_profiles(cameras)
        assert db.execute("SELECT revision FROM legacy_profiles").fetchone() == (6,)
        assert store.load() == before
        db.execute("DROP TRIGGER reject")
    profiles.import_profiles(cameras)
    updated = store.load()
    assert updated["programId"] == "pip" and not updated["programEnabled"]
    assert len(updated["scenes"]) == 1 and updated["scenes"][0]["part"]


def test_revision_five_upgrade_rolls_back_credentials_and_retries(tmp_path, cameras, profiles, keyring):
    profile = profiles.create("Local")
    original = keyring.values.copy()
    with closing(sqlite3.connect(tmp_path / "preview.sqlite")) as db:
        db.execute("INSERT INTO legacy_profiles VALUES (?, ?, 5)", (cameras[0].source_id, profile))
        db.execute("""CREATE TRIGGER stop BEFORE UPDATE ON legacy_profiles
                        BEGIN SELECT RAISE(FAIL, 'storage error'); END""")
        db.commit()
        with pytest.raises(sqlite3.IntegrityError):
            profiles.import_profiles(cameras)
        assert keyring.values == original
        assert db.execute("SELECT revision FROM legacy_profiles").fetchall() == [(5,)]
        for table in ("scene_workspaces", "scene_collections"):
            assert not db.execute(f"SELECT 1 FROM {table}").fetchall()
        db.execute("DROP TRIGGER stop")
        profiles.import_profiles(cameras)
        assert db.execute("SELECT revision FROM legacy_profiles").fetchall() == [
            (profile_repository._IMPORT_REVISION,)
        ]
    assert profiles.load_catalog() == {profile: "Local"}
    store = scene_store(tmp_path, profile)
    assert len(store.load()["cameras"]) == 3
    edited = store.execute("renameCollection", {"name": "Changed"})
    saved = keyring.values.copy()
    profiles.close()
    profiles.import_profiles(cameras)
    assert scene_store(tmp_path, profile).load() == edited
    assert keyring.values == saved


@pytest.mark.parametrize("failure", ["missing", "corrupt", "partial_write"])
def test_vault_failure_leaves_no_new_profile_or_credentials(cameras, profiles, keyring, failure, monkeypatch):
    if failure == "missing":
        del keyring.values[keyring.service, CONTROL]
    elif failure == "corrupt":
        keyring.values[keyring.service, CONTROL] = "control-secret"
    else:
        save = keyring.set_password

        def fail(service, ref, value):
            save(service, ref, value)
            if "control-secret" in value:
                raise OSError("control-secret")

        monkeypatch.setattr(keyring, "set_password", fail)
    original = keyring.values.copy()
    with pytest.raises(ValueError) as error:
        profiles.import_profiles(cameras)
    assert "control-secret" not in str(error.value)
    assert profiles.load_catalog() == {}
    assert keyring.values == original


def test_existing_workspace_and_tombstone_skip_source_and_vault(tmp_path, cameras, profiles, keyring):
    profile = profiles.create("Local")
    store = scene_store(tmp_path, profile)
    edited = store.execute("renameCollection", {"name": "Keep"})
    with closing(sqlite3.connect(tmp_path / "preview.sqlite")) as db, db:
        db.execute("INSERT INTO legacy_profiles VALUES (?, ?, 5)", (cameras[0].source_id, profile))
    keyring.values.clear()
    profiles.import_profiles(cameras)
    assert store.load() == edited
    profiles.remove(profile)
    with closing(sqlite3.connect(tmp_path / "preview.sqlite")) as db, db:
        db.execute("UPDATE legacy_profiles SET revision=5")
    profiles.import_profiles(cameras)
    assert profiles.load_catalog() == {}


@pytest.mark.parametrize(
    "damage",
    [
        "future",
        "missing",
        "cycle",
        "duplicate",
        "bad_action",
        "bad_part",
        "bad_enabled",
        "bad_recording",
        "unsafe_uri",
        "escape",
        "unsupported_layer",
        "oversize",
    ],
)
def test_invalid_source_cannot_mark_the_batch_complete(tmp_path, profiles, cameras, keyring, damage):
    root = tmp_path / "profiles/hall"
    path = root / "scene_profiles/first.json"
    raw = document("one")
    if damage == "future":
        write(path, raw | {"schema_version": 15})
    elif damage == "missing":
        path.unlink()
    elif damage == "unsupported_layer":
        raw["scenes"][0]["layers"][0]["source_id"] = "solin.source.no-signal"
        write(path, raw)
    elif damage == "oversize":
        path.write_bytes(b" " * (8 * 1024 * 1024) + json.dumps(raw).encode())
    elif damage == "cycle":
        raw["scenes"][0]["layers"][0]["source_id"] = "nested"
        write(path, raw)
    elif damage == "duplicate":
        path.write_text('{"schema_version":14,' + json.dumps(raw)[1:], encoding="utf-8")
    elif damage == "bad_part":
        raw["scenes"][0]["part"] = 1
        write(path, raw)
    elif damage == "bad_recording":
        catalog_path = root / "scene_profiles.json"
        catalog = json.loads(catalog_path.read_text())
        del catalog["collections"][1]["recording"]["resolution"]
        write(catalog_path, catalog)
    elif damage == "bad_enabled":
        runtime = root / "scenes_runtime.json"
        state = json.loads(runtime.read_text(encoding="utf-8"))
        state["states"][0]["outputs"][1]["enabled"] = "false"
        write(runtime, state)
    elif damage == "bad_action":
        raw["scenes"][0]["entry_actions"] = [{"type": "recall_ptz_preset", "preset_id": "missing"}]
        write(path, raw)
    elif damage == "unsafe_uri":
        resources = root / "scene_resources.json"
        record = json.loads(resources.read_text(encoding="utf-8"))
        record["cameras"][1]["configuration"]["uri"] = "rtsp://private-login:stream-secret@camera.invalid"
        write(resources, record)
    else:
        write(
            root / "scene_profiles.json",
            {
                "schema_version": 3,
                "collections": [{"id": "../outside", "name": "Bad"}],
                "active_collection_id": "../outside",
            },
        )
    original = keyring.values.copy()
    with pytest.raises(ValueError) as error:
        profiles.import_profiles(cameras)
    assert "stream-secret" not in str(error.value)
    assert not profiles.load_catalog() and keyring.values == original


def test_editor_open_during_credential_copy_wins_and_staged_entries_are_retired(
    tmp_path, profiles, cameras, keyring, monkeypatch
):
    profile = profiles.create("Local")
    with closing(sqlite3.connect(tmp_path / "preview.sqlite")) as db, db:
        db.execute("INSERT INTO legacy_profiles VALUES (?, ?, 5)", (cameras[0].source_id, profile))
    original = keyring.values.copy()
    save = keyring.set_password
    store = scene_store(tmp_path, profile)

    def concurrent_save(service, ref, value):
        save(service, ref, value)
        store.execute("renameCollection", {"name": "Live edit"})

    monkeypatch.setattr(keyring, "set_password", concurrent_save)
    with pytest.raises(ValueError):
        profiles.import_profiles(cameras)
    assert keyring.values == original
    profiles.import_profiles(cameras)
    assert store.load()["collections"][0]["name"] == "Live edit"
    assert not store.load()["cameras"]


def test_single_document_with_inline_cameras_and_presets(tmp_path, profiles):
    registry = tmp_path / "profiles.json"
    write(registry, {"profiles": [{"id": "old", "name": "Old"}]})
    source = LegacySource(lambda: registry, lambda *_: {})
    raw = document("legacy")
    raw["sources"].append(
        {
            "type": "local_camera",
            "id": "camera",
            "name": "Stage",
            "configuration": {
                "device_id": "fake-device",
                "ptz_binding": {"protocol": "visca_ip", "host": "camera.invalid"},
            },
        }
    )
    raw["camera_presets"].append(
        {"id": "preset", "name": "Wide", "camera_source_id": "camera", "remote_token": "2"}
    )
    raw["scenes"][0]["entry_actions"] = [{"type": "recall_ptz_preset", "preset_id": "preset"}]
    write(tmp_path / "profiles/old/scenes.json", raw)
    profiles.import_profiles(source.read())
    (profile,) = profiles.load_catalog()
    doc = scene_store(tmp_path, profile).load()
    assert doc["cameras"][0]["presets"][0]["id"] == doc["scenes"][0]["entryActions"][0]["presetId"]
    assert doc["cameras"][0]["mode"] == {}


def test_failed_later_profile_retires_previously_staged_credentials(tmp_path, profiles, cameras, keyring):
    registry = tmp_path / "profiles.json"
    write(registry, {"profiles": [{"id": "hall", "name": "Hall"}, {"id": "second", "name": "Second"}]})
    write(tmp_path / "profiles/second/scenes.json", {"schema_version": 99})
    original = keyring.values.copy()
    with pytest.raises(ValueError):
        profiles.import_profiles(LegacySource(lambda: registry, lambda *_: {}).read())
    assert profiles.load_catalog() == {}
    assert keyring.values == original
