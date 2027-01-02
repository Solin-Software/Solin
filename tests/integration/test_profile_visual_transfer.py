"""Portable visuals through the real feature stores and the caller's SQLite transaction."""

import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest

from solin.core.cameras import vault
from solin.features.bible.projection.storage import PersonalTheme, ThemeRepository
from solin.features.bible.projection.themes import THEMES
from solin.features.compositions.model import BUILTIN_IMAGES, Document, Layer, Preset
from solin.features.compositions.repository import Library, Repository
from solin.features.profiles import transfer_visuals as transfer
from solin.features.profiles.repository import ProfileRepository
from solin.features.scenes.commands import ROOM_COLLECTION_ID
from solin.features.scenes.operator_store import OperatorStore, default_recording
from solin.features.scenes.store import SceneStore, credential_references

NAMES = ("Default", "Media", "Camera")
IMAGE = "a" * 64 + ".png"
BACKGROUND = "b" * 64 + ".png"
CAMERA = {
    "id": "front",
    "name": "Front",
    "kind": "rtsp",
    "deviceId": "",
    "uri": "rtsp://camera/live",
    "latency": 200,
    "mode": {},
    "transport": "tcp",
    "credentialRef": "c" * 32,
    "ptz": {
        "protocol": "onvif",
        "endpoint": "https://camera/ptz",
        "profileToken": "main",
        "credentialRef": "d" * 32,
    },
    "presets": [{"id": "view", "name": "Wide", "remoteToken": "wide", "position": None}],
}


@pytest.fixture
def profiles(tmp_path: Path, monkeypatch):
    def unexpected(*args):
        pytest.fail("Profile transfer accessed the credential vault")

    for method in ("resolve", "store", "discard", "read_installed_entry", "_backend"):
        monkeypatch.setattr(vault, method, unexpected)
    path = tmp_path / "profiles.db"
    with closing(ProfileRepository(path)) as repo:
        source, target = repo.create("Source"), repo.create("Target")
    with closing(sqlite3.connect(path, isolation_level=None)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        yield path, db, source, target


def portable(value):
    return json.loads(json.dumps(value, allow_nan=False))


@pytest.fixture
def scenes(profiles):
    path, db, source, _ = profiles
    store = SceneStore(path, source, NAMES)
    media = store.load()["mediaId"]
    store.execute("saveCamera", dict(camera=CAMERA, adding=True, sceneId=media, name="Front"))
    action = dict(presetId="view", timeoutMs=1000, onTimeout="keep_current")
    store.execute("setEntryActions", dict(id=media, entryActions=[action]))
    store.execute("createCollection", dict(name="Alternate"))
    store.execute("createScene", dict(name="Discussion"), room=True)
    return portable(transfer.read_scenes(db, source))


def test_all_collections_keep_camera_bindings_without_logins(profiles, scenes):
    path, db, source, target = profiles
    assert set(credential_references(db, source)) == {"c" * 32, "d" * 32}
    assert "credentialRef" not in json.dumps(scenes)
    value = transfer.validate_scenes(scenes)
    assert portable(value) == value
    db.execute("BEGIN")
    transfer.write_scenes(db, target, value)
    assert not credential_references(db, target)
    assert transfer.read_scenes(db, target) == scenes
    db.commit()
    store = SceneStore(path, target, NAMES)
    active = store.load()
    assert active["revision"] == 1
    camera = active["cameras"][0]
    assert camera["credentialRef"] == camera["ptz"]["credentialRef"] == ""
    assert camera["ptz"]["profileToken"] == "main"
    assert active["scenes"][0]["entryActions"][0]["presetId"] == "view"
    assert store.room_document["scenes"][-1]["name"] == "Discussion"
    other = store.execute("activateCollection", {"id": active["collections"][1]["id"]})
    assert other["scenes"][1]["layers"][0]["sourceId"] == camera["id"]


@pytest.mark.parametrize("kind", ["local", "rtsp"])
@pytest.mark.parametrize(
    "control",
    [
        {},
        CAMERA["ptz"],
        dict(protocol="visca_ip", host="camera.local", port=52381, transport="udp"),
        dict(protocol="visca_serial", deviceId="COM3", baudRate=9600, cameraAddress=7),
    ],
)
def test_unassigned_camera_also_excludes_credentials(profiles, scenes, kind, control):
    path, db, source, target = profiles
    camera = CAMERA | dict(id="spare", ptz=control, presets=[])
    if kind == "local":
        camera.update(kind=kind, deviceId="webcam", uri="", credentialRef="")
    SceneStore(path, source, NAMES).execute("saveCamera", dict(camera=camera, adding=False))
    value = portable(transfer.read_scenes(db, source))
    assert "credentialRef" not in json.dumps(value)
    assert len(value["catalog"]["cameras"]) == 2
    db.execute("BEGIN")
    transfer.write_scenes(db, target, transfer.validate_scenes(value))
    assert not credential_references(db, target)
    assert transfer.read_scenes(db, target) == value
    db.rollback()

    spare = value["catalog"]["cameras"][1]
    for record in (spare, spare["ptz"]):
        record["credentialRef"] = "e" * 32
        with pytest.raises(ValueError):
            transfer.validate_scenes(value)
        db.execute("BEGIN")
        with pytest.raises(ValueError):
            transfer.write_scenes(db, target, value)
        assert transfer.read_scenes(db, target) is None
        db.rollback()
        del record["credentialRef"]


@pytest.mark.parametrize(
    "patch",
    [
        {"ptz": None},
        {"ptz": ["credentialRef"]},
        {"ptz": {"credentialRef": "e" * 32}},
        {"mode": {"credentialRef": "e" * 32}},
        {"presets": [CAMERA["presets"][0] | {"credentialRef": "e" * 32}]},
        {"uri": "rtsp://camera/live?%70assword=private"},
        {"password": "private"},
        {"profileId": "another"},
    ],
)
def test_malformed_camera_never_reaches_storage(profiles, scenes, patch):
    _, db, _, target = profiles
    scenes["catalog"]["cameras"][0].update(patch)
    with pytest.raises(ValueError):
        transfer.validate_scenes(scenes)
    db.execute("BEGIN")
    with pytest.raises(ValueError):
        transfer.write_scenes(db, target, scenes)
    assert transfer.read_scenes(db, target) is None


def test_export_validates_stored_camera_before_removing_references(profiles, scenes):
    _, db, source, _ = profiles
    db.execute(
        """UPDATE scene_workspaces SET catalog=json_set(catalog, '$.cameras[0].ptz.credentialRef', 42)
           WHERE profile_id=?""",
        (source,),
    )
    with pytest.raises(ValueError):
        transfer.read_scenes(db, source)


def test_older_workspace_without_room_or_program_routes_uses_scene_defaults(profiles, scenes):
    path, db, _, target = profiles
    del scenes["collections"][ROOM_COLLECTION_ID]
    for document in scenes["collections"].values():
        del document["programId"], document["programEnabled"]
    value = transfer.validate_scenes(scenes)
    db.execute("BEGIN")
    transfer.write_scenes(db, target, value)
    db.commit()
    store = SceneStore(path, target, NAMES)
    app = store.load()
    assert not app["programEnabled"] and app["programId"] in {scene["id"] for scene in app["scenes"]}
    assert store.room_document["scenes"]


def test_wrong_camera_container_cannot_be_coerced_to_an_empty_list(scenes):
    scenes["catalog"]["cameras"] = {}
    for document in scenes["collections"].values():
        for scene in document["scenes"]:
            scene["layers"] = []
            scene.pop("entryActions", None)
    with pytest.raises(ValueError):
        transfer.validate_scenes(scenes)


@pytest.mark.parametrize("defect", ["uri", "endpoint", "missing", "orphan", "inactive", "room", "approval"])
def test_invalid_scenes_are_rejected_as_a_section(scenes, defect):
    camera = scenes["catalog"]["cameras"][0]
    documents = scenes["collections"]
    inactive = scenes["catalog"]["collections"][1]["id"]
    match defect:
        case "uri":
            camera["uri"] = "rtsp://user:password@camera/live"
        case "endpoint":
            camera["ptz"]["endpoint"] += "?token=private"
        case "missing":
            del documents[inactive]
        case "orphan":
            documents["extra"] = documents[inactive]
        case "inactive":
            documents[inactive]["version"] = 99
        case "room":
            documents[ROOM_COLLECTION_ID]["programEnabled"] = True
        case "approval":
            scenes["approved_devices"] = ["untrusted"]
    with pytest.raises(ValueError):
        transfer.validate_scenes(scenes)


def test_independent_operator_and_recording_settings_exclude_recovery(profiles):
    path, db, source, target = profiles
    db.execute(
        "INSERT INTO recording_journal(profile_id, staging, destination) VALUES (?, 'tmp', 'out')", (source,)
    )
    assert transfer.read_scenes(db, source) is None
    operator = OperatorStore(path, source)
    operator.set_dock(2)
    operator.set_card_mode("controls")
    operator.set_picture("view", "abc123")
    operator.set_window("preview", json.dumps(dict(x=2, y=3, width=640, height=480)))
    operator.set_recording(default_recording() | dict(resolution=1080, output_directory=str(path.parent)))
    value = transfer.validate_scenes(portable(transfer.read_scenes(db, source)))
    db.execute("BEGIN")
    transfer.write_scenes(db, target, value)
    db.commit()
    restored = OperatorStore(path, target)
    assert restored.load() == operator.load()
    assert restored.recording() == operator.recording()
    assert not db.execute("SELECT 1 FROM scene_workspaces").fetchall()
    assert db.execute("SELECT profile_id FROM recording_journal").fetchall() == [(source,)]


@pytest.mark.parametrize(
    "invalid",
    [
        {"recording": default_recording() | {"resolution": True}},
        {"recording": default_recording() | {"output_directory": "relative"}},
        {"operator": [["dock", "", "3"]]},
        {"operator": [["card_mode", "", "future"]]},
        {"operator": [["pictures", "view", "../unsafe"]]},
        {"operator": [["dock", "", "1"], ["dock", "", "2"]]},
        {"operator": [["windows", "key", '{"version": 7}']]},
        {"recording": default_recording() | {"output_directory": "\ud800"}},
        {"recording_journal": []},
    ],
)
def test_invalid_preferences_are_rejected_before_writing(invalid):
    with pytest.raises(ValueError):
        transfer.validate_scenes(invalid)


@pytest.mark.parametrize(
    "validate, raw",
    [
        (transfer.validate_bible_themes, {"themes": [{}]}),
        (transfer.validate_bible_themes, {"themes": [{"design": None}]}),
        (transfer.validate_scenes, {"catalog": {"cameras": [None]}, "collections": {}}),
        (transfer.validate_compositions, {"presets": [None]}),
    ],
)
def test_malformed_records_report_section_incompatibility(validate, raw):
    with pytest.raises(ValueError):
        validate(raw)


@pytest.fixture
def libraries(profiles):
    path, db, source, _ = profiles
    layers = (
        Layer("title", "text", "Title", text="Welcome"),
        Layer("art", "image", "Image", source=IMAGE),
        Layer("background", "image", "Background", source=BUILTIN_IMAGES["botanical"]),
    )
    library = Library((Preset("mine", "Mine", Document(layers)),), "mine", True, False, ("#abcdef",))
    themes = (
        PersonalTheme("1" * 32, "Ocean", replace(THEMES["night"], image=BACKGROUND)),
        PersonalTheme("2" * 32, "Paper", THEMES["paper"]),
    )
    Repository(path, source).save(library)
    ThemeRepository(path, source).save(0, themes)
    return portable(transfer.read_compositions(db, source)), portable(transfer.read_bible_themes(db, source))


def test_libraries_preserve_identity_preferences_and_only_managed_references(profiles, libraries):
    path, db, source, target = profiles
    compositions = transfer.validate_compositions(libraries[0])
    bible = transfer.validate_bible_themes(libraries[1])
    assert portable(compositions) == compositions and portable(bible) == bible
    assert transfer.composition_images(compositions) == {IMAGE}
    assert transfer.bible_images(bible) == {BACKGROUND}
    assert transfer.bible_keys(bible) == {"1" * 32, "2" * 32}
    db.execute("BEGIN")
    transfer.write_compositions(db, target, compositions)
    transfer.write_bible_themes(db, target, bible)
    db.commit()
    assert Repository(path, target).load() == Repository(path, source).load()
    assert ThemeRepository(path, target).load() == ThemeRepository(path, source).load()


def test_caller_can_roll_back_every_section(profiles, scenes, libraries):
    _, db, _, target = profiles
    db.execute("BEGIN")
    transfer.write_scenes(db, target, scenes)
    transfer.write_compositions(db, target, libraries[0])
    transfer.write_bible_themes(db, target, libraries[1])
    assert db.in_transaction
    db.rollback()
    assert transfer.read_scenes(db, target) is None
    assert transfer.read_compositions(db, target) is None
    assert transfer.read_bible_themes(db, target) is None


@pytest.mark.parametrize("defect", ["version", "image", "duplicate"])
def test_libraries_reject_unsupported_records_without_partial_recovery(libraries, defect):
    compositions, bible = libraries
    document = compositions["presets"][0]["document"]
    theme = bible["themes"][0]
    match defect:
        case "version":
            document["schema_version"] = 2
            theme["schema_version"] = 2
        case "image":
            document["layers"][1]["source"] = "../photo.png"
            theme["design"]["image"] = "https://host/photo.png"
        case "duplicate":
            compositions["presets"].append(compositions["presets"][0])
            bible["themes"].append(theme)
    with pytest.raises(ValueError):
        transfer.validate_compositions(compositions)
    with pytest.raises(ValueError):
        transfer.validate_bible_themes(bible)
