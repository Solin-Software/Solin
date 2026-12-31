import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from uuid import UUID

import pytest

from solin.core.cameras import vault
from solin.core.media.protocol import encode
from solin.core.scenes.windows import mac_target
from solin.features.profiles import schema
from solin.features.profiles.repository import ProfileRepository
from solin.features.profiles.worker import Command, execute
from solin.features.scenes import store as scene_store
from solin.features.scenes.commands import fresh, fresh_room
from solin.features.scenes.operator_store import OperatorStore
from solin.features.scenes.room import combined_document
from solin.features.scenes.store import SceneStore, encode_catalog, encode_collection

NAMES = ("Default", "Media", "Camera")
CAMERA = {
    "id": "local-1",
    "name": "Stage",
    "kind": "local",
    "deviceId": "/dev/video0",
    "uri": "",
    "latency": 200,
    "mode": {},
    "transport": "tcp",
    "credentialRef": "",
}


@pytest.fixture
def database(tmp_path: Path) -> tuple[Path, str]:
    path = tmp_path / "profiles.sqlite"
    with closing(ProfileRepository(path)) as profiles:
        return path, profiles.create("First")


@pytest.fixture
def store(database: tuple[Path, str]) -> SceneStore:
    return SceneStore(*database, NAMES)


def create_and_activate(store: SceneStore, name: str) -> dict:
    created = store.execute("createCollection", {"name": name})
    return store.execute("activateCollection", {"id": created["collections"][-1]["id"]})


def _window_settings(platform: str, target: str) -> dict:
    return dict(
        platform=platform,
        target=target,
        label="Report",
        priority="title",
        method="auto",
        cursor=False,
        clientArea=True,
    )


@pytest.mark.parametrize(
    "platform,target",
    [
        ("windows", "Report:Editor:editor.exe"),
        ("x11", "0\r\nReport\r\nEditor"),
        ("macos", mac_target("org.example.Editor", " Report: résumé ")),
        ("macos", mac_target("/Applications/My Editor.app/Contents/MacOS/Editor", "Report")),
    ],
)
def test_window_layers_survive_reopen_and_duplicate_independently(database, store, platform, target):
    path, profile = database
    scene = store.load()["scenes"][1]["id"]
    settings = _window_settings(platform, target)
    args = dict(sceneId=scene, kind="window", name="Report", window=settings)
    layer = store.execute("addLayer", args)["scenes"][1]["layers"][0]
    assert layer["window"] == settings and layer["sourceId"] == layer["id"]
    assert SceneStore(path, profile, NAMES).load()["scenes"][1]["layers"] == [layer]
    duplicate = store.execute("duplicateScene", {"id": scene})["scenes"][-1]
    copied = duplicate["layers"][0]
    assert copied["sourceId"] != layer["sourceId"]
    edit = dict(sceneId=duplicate["id"], id=copied["id"])
    for change in (
        dict(cursor=1),
        dict(method="invalid"),
        dict(target=""),
        dict(priority="any"),
        dict(platform="unknown"),
        dict(label="bad\x00title"),
        dict(capture_audio=True),
    ):
        with pytest.raises(ValueError):
            store.execute("updateLayer", edit | dict(window=settings | change))
    edited = store.execute("updateLayer", edit | dict(window=settings | dict(cursor=True)))
    assert edited["scenes"][-1]["layers"][0]["window"]["cursor"]
    assert edited["scenes"][1]["layers"] == [layer]
    assert store.execute("undo", {})["scenes"][-1] == duplicate
    store.execute("updateLayer", edit | dict(locked=True))
    with pytest.raises(ValueError, match="locked"):
        store.execute("updateLayer", edit | dict(window=settings | dict(priority="exe")))


@pytest.mark.parametrize(
    "change",
    [
        dict(priority="exe"),
        dict(priority="class"),
        dict(method="wgc"),
        dict(method="bitblt"),
        dict(clientArea=False),
        dict(clientArea=1),
        dict(windowId=42),
        dict(target="42"),
        dict(target='["org.example.Editor","Report",42]'),
        dict(target=r'["org.example.Editor","\u0052eport"]'),
    ],
)
def test_macos_window_rejects_noncanonical_or_unsupported_settings(store, change):
    scene = store.load()["scenes"][1]["id"]
    settings = _window_settings("macos", mac_target("org.example.Editor", "Report"))
    with pytest.raises(ValueError, match="^invalid$"):
        store.execute("addLayer", dict(sceneId=scene, kind="window", name="Report", window=settings | change))
    assert not store.load()["scenes"][1]["layers"]


def test_upgrade_seeds_once_and_cascades_with_profile(database):
    path, profile = database
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DROP TABLE scene_workspaces")
        db.execute("DROP TABLE scene_collections")
        db.execute("PRAGMA user_version=13")
    with closing(ProfileRepository(path)) as profiles:
        assert profile in profiles.load_catalog()
        store = SceneStore(path, profile, NAMES)
        doc = store.load()
        media, camera = doc["scenes"]
        assert doc["baseId"] == doc["mediaId"] == media["id"]
        assert doc["automatic"] and not camera["layers"] and not doc["cameras"]
        assert [layer["sourceId"] for layer in media["layers"]] == ["content"]
        assert doc["transition"] == {"kind": "dissolve", "duration": 350}
        assert json.loads(json.dumps(doc)) == doc
        assert SceneStore(path, profile, ("A", "B", "C")).load() == doc
        profiles.remove(profile)
        with pytest.raises(ValueError, match="^not_found$"):
            store.load()
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (schema._VERSION,)
        for table in ("scene_workspaces", "scene_collections"):
            assert not db.execute(f"SELECT 1 FROM {table}").fetchall()


def test_camera_image_upgrade_marks_the_catalog_before_the_first_edit(database, store):
    path, profile = database
    original = add_camera(store)
    room = store.room_document
    query = "SELECT revision, catalog FROM scene_workspaces WHERE profile_id=?"
    with closing(sqlite3.connect(path)) as db, db:
        before = db.execute(query, (profile,)).fetchone()
        db.execute("PRAGMA user_version=49")
    with closing(ProfileRepository(path)) as profiles:
        assert profile in profiles.load_catalog()
    with closing(sqlite3.connect(path)) as db:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        assert version == schema._VERSION and version >= 50
        assert db.execute(query, (profile,)).fetchone() == before
    reopened = SceneStore(path, profile, NAMES)
    assert reopened.load() == original
    assert reopened.room_document == room


def test_camera_image_upgrade_does_not_mark_an_invalid_database(database):
    path, _ = database
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DROP TABLE scene_collections")
        db.execute("PRAGMA user_version=49")
    with closing(sqlite3.connect(path)) as db:
        with pytest.raises(sqlite3.DatabaseError):
            schema.initialize(db)
        assert db.execute("PRAGMA user_version").fetchone() == (49,)


def test_operator_preferences_are_independent_of_workspace_creation_and_scene_writes(database, store):
    path, profile = database
    operator = OperatorStore(path, profile)
    assert not operator.enabled()
    defaults = operator.load()
    assert defaults == {"dock": 0, "cardMode": "direct", "windows": {}, "pictures": {}}
    operator.set_card_mode("controls")
    operator.set_dock(1)
    operator.set_window("preview", "geometry")
    operator.set_picture("camera/preset", "first")
    with closing(sqlite3.connect(path)) as db:
        assert not db.execute("SELECT 1 FROM scene_workspaces").fetchall()
    live = store.execute("setProgramEnabled", {"enabled": True})
    assert operator.enabled() and not store.can_undo
    created = store.execute("createCollection", {"name": "Other"})
    assert operator.enabled()
    other = store.execute("activateCollection", {"id": created["collections"][-1]["id"]})
    assert not operator.enabled()
    reopened = OperatorStore(path, profile)
    reopened.set_dock(2)
    operator.set_picture("camera/preset", "updated")
    reopened.set_window("another", "new")
    assert store.load() == other
    store.execute("activateCollection", {"id": live["collectionId"]})
    assert reopened.enabled()
    expected = {
        "dock": 2,
        "cardMode": "controls",
        "windows": {"preview": "geometry", "another": "new"},
        "pictures": {"camera/preset": "updated"},
    }
    assert operator.load() == expected
    with closing(ProfileRepository(path)) as profiles:
        second = OperatorStore(path, profiles.create("Second"))
        assert second.load() == defaults and not second.enabled()
        second.set_picture("camera/preset", "second")
        operator.set_picture("camera/preset", "")
        assert reopened.load() == expected | {"pictures": {}}
        profiles.remove(profile)
        assert operator.load() == defaults and not operator.enabled()
        assert second.load()["pictures"] == {"camera/preset": "second"}


def test_card_mode_upgrade_preserves_operator_rows_across_profiles(database, store):
    path, profile = database
    with closing(ProfileRepository(path)) as profiles:
        other = profiles.create("Second")
    workspace = store.load()
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DROP TABLE scene_operator")
        db.execute("""
            CREATE TABLE scene_operator (
                profile_id TEXT NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
                kind TEXT NOT NULL CHECK (kind IN ('dock', 'windows', 'pictures')),
                key TEXT NOT NULL,
                value TEXT NOT NULL,
                CHECK (CASE WHEN kind = 'dock' THEN key = '' AND value IN ('0','1','2')
                            ELSE length(key) > 0 END),
                PRIMARY KEY (profile_id, kind, key)
            ) STRICT
        """)
        db.execute("PRAGMA user_version=16")
    first = OperatorStore(path, profile)
    second = OperatorStore(path, other)
    first.set_dock(2)
    first.set_picture("preset", "token")
    second.set_window("preview", "geometry")
    with closing(ProfileRepository(path)) as profiles:
        assert profiles.load_catalog() == {profile: "First", other: "Second"}
    assert first.load()["cardMode"] == second.load()["cardMode"] == "direct"
    first.set_card_mode("both")
    second.set_card_mode("controls")
    assert first.load() == {"dock": 2, "cardMode": "both", "windows": {}, "pictures": {"preset": "token"}}
    assert second.load()["windows"] == {"preview": "geometry"}
    assert second.load()["cardMode"] == "controls"
    assert store.load() == workspace


def test_invalid_card_mode_never_replaces_a_valid_choice_or_blocks_other_preferences(database):
    path, profile = database
    operator = OperatorStore(path, profile)
    operator.set_dock(1)
    operator.set_card_mode("both")
    with pytest.raises(ValueError):
        operator.set_card_mode("unknown")
    assert operator.load()["cardMode"] == "both"
    with closing(sqlite3.connect(path)) as db, db:
        corrupt = "UPDATE scene_operator SET value='unknown' WHERE profile_id=? AND kind='card_mode'"
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(corrupt, (profile,))
        db.execute("PRAGMA ignore_check_constraints=ON")
        db.execute(corrupt, (profile,))
    assert operator.load()["cardMode"] == "direct"
    assert operator.load()["dock"] == 1
    operator.set_card_mode("controls")
    assert operator.load()["cardMode"] == "controls"


def test_v14_camera_placeholder_is_stable_through_reordering_and_undo(store, database):
    doc = store.load()
    with closing(sqlite3.connect(database[0])) as db, db:
        db.execute(
            "UPDATE scene_collections SET document=json_remove(document,'$.programId','$.programEnabled') WHERE id=?",
            (doc["collectionId"],),
        )
        db.execute("PRAGMA user_version=14")
    with closing(ProfileRepository(database[0])) as profiles:
        profiles.load_catalog()
    assert store.load() == doc
    reordered = store.execute("moveScene", dict(id=doc["programId"], index=0))
    assert reordered["programId"] == doc["programId"]
    selected = store.execute("setRoutes", dict(baseId=doc["programId"], programId=doc["baseId"]))
    assert store.execute("undo", {})["programId"] == selected["programId"]
    assert store.execute("redo", {})["programId"] == selected["programId"]


def test_routes_and_history_have_independent_lifetimes(store, database: tuple[Path, str]):
    doc = store.load()
    media, camera = doc["scenes"]
    cleared = store.execute("setMedia", {"id": ""})
    assert cleared["mediaId"] == ""
    routes = dict(baseId=camera["id"], programId=doc["programId"])
    projected = store.execute("setRoutes", routes)
    assert projected["revision"] > cleared["revision"] > doc["revision"]
    assert projected["automatic"]
    assert store.execute("setRoutes", routes) == projected
    manual = store.execute("setAutomatic", {"enabled": False})
    undone = store.execute("undo", {})
    assert undone["revision"] > manual["revision"]
    assert undone["mediaId"] == media["id"] and undone["baseId"] == camera["id"]
    assert not undone["automatic"] and not store.can_undo and store.can_redo
    redone = store.execute("redo", {})
    assert redone["revision"] > undone["revision"] and not redone["mediaId"]
    assert SceneStore(*database, NAMES).load() == redone


def test_part_history_keeps_both_live_routes_and_program_state(store, database: tuple[Path, str]):
    doc = store.load()
    media, camera = (scene["id"] for scene in doc["scenes"])
    assert doc["programId"] == camera and not doc["programEnabled"]
    assert store.execute("setPart", dict(id=media, enabled=False)) == doc
    marked = store.execute("setPart", dict(id=media, enabled=True))
    assert marked["scenes"][0]["part"]
    routes = dict(baseId=camera, programId=media)
    changed = store.execute("setRoutes", routes)
    assert changed["revision"] == marked["revision"] + 1
    store.execute("setProgramEnabled", dict(enabled=True))
    undone = store.execute("undo", {})
    assert not undone["scenes"][0].get("part")
    assert undone["programEnabled"] and routes.items() <= undone.items()
    assert not store.can_undo
    manual = store.execute("setAutomatic", dict(enabled=False, baseId=media, programId=camera))
    assert not manual["automatic"] and manual["baseId"] == media and manual["programId"] == camera
    restored = store.execute("redo", {})
    assert restored["scenes"] == marked["scenes"]
    assert restored["baseId"] == media and restored["programId"] == camera and restored["programEnabled"]
    assert SceneStore(*database, NAMES).load() == restored


def test_invalid_program_edits_are_atomic(store):
    doc = store.load()
    camera = doc["programId"]
    for action, args in (
        ("setRoutes", dict(baseId=camera, programId="missing")),
        ("setRoutes", dict(baseId="missing", programId=camera)),
        ("setAutomatic", dict(enabled=False, baseId=camera, programId="missing")),
        ("setProgramEnabled", dict(enabled=1)),
        ("setPart", dict(id=camera, enabled=0)),
        ("setPart", dict(id="missing", enabled=True)),
    ):
        with pytest.raises(ValueError):
            store.execute(action, args)
    assert store.load() == doc and not store.can_undo


def test_replacement_only_redirects_routes_using_the_deleted_scene(store):
    doc = store.execute("createScene", dict(name="Extra"))
    extra = doc["scenes"][-1]["id"]
    camera = doc["programId"]
    with pytest.raises(ValueError, match="^replacement_required$"):
        store.execute("deleteScene", dict(id=camera, replacementId=""))
    deleted = store.execute("deleteScene", dict(id=camera, replacementId=extra))
    assert deleted["baseId"] == doc["baseId"] and deleted["programId"] == extra
    restored = store.execute("undo", {})
    assert restored["programId"] == extra
    store.execute("setRoutes", dict(baseId=camera, programId=camera))
    redone = store.execute("redo", {})
    assert redone["baseId"] in {s["id"] for s in redone["scenes"]} and redone["programId"] == extra
    store.execute("undo", {})
    store.execute("setRoutes", dict(baseId=camera, programId=camera))
    both = store.execute("deleteScene", dict(id=camera, replacementId=extra))
    assert both["baseId"] == both["programId"] == extra


def test_camera_and_layer_are_atomic_and_catalog_survives_undo(store, database: tuple[Path, str]):
    doc = store.load()
    media, camera = doc["scenes"]
    args = {"adding": True, "sceneId": media["id"], "camera": CAMERA, "name": media["layers"][0]["name"]}
    with pytest.raises(ValueError, match="^duplicate_name$"):
        store.execute("saveCamera", args)
    assert store.load() == doc and not store.can_undo
    added = store.execute("saveCamera", args | {"sceneId": camera["id"]})
    assert added["scenes"][1]["layers"][0]["sourceId"] == CAMERA["id"]
    undone = store.execute("undo", {})
    assert not undone["scenes"][1]["layers"] and undone["cameras"] == [CAMERA]
    updated = CAMERA | {"deviceId": "/dev/video1"}
    store.execute("saveCamera", args | {"adding": False, "camera": updated})
    assert store.execute("redo", {})["cameras"] == [updated]
    other = create_and_activate(store, "Other")
    assert not store.can_undo and other["collectionId"] != doc["collectionId"]
    assert other["scenes"][1]["layers"][0]["sourceId"] == CAMERA["id"]
    assert other["cameras"] == [updated]
    with closing(ProfileRepository(database[0])) as profiles:
        second = SceneStore(database[0], profiles.create("Second"), NAMES)
        assert not second.load()["cameras"]
    with pytest.raises(ValueError, match="^duplicate_name$"):
        store.execute("renameCollection", {"name": "  DEFAULT "})
    store.execute("renameCollection", {"name": "Upstairs"})
    original = store.execute("activateCollection", {"id": doc["collectionId"]})
    assert original["cameras"] == [updated]
    remaining = store.execute("deleteCollection", {"id": other["collectionId"]})
    assert remaining["collectionId"] == other["collectionId"]
    assert len(remaining["collections"]) == 1
    assert SceneStore(*database, NAMES).load() == remaining


def test_creation_preserves_active_collection_and_history(store, database: tuple[Path, str]):
    edited = store.execute("createScene", {"name": "Stage"})
    later = store.execute("createScene", {"name": "Lobby"})
    before = store.execute("undo", {})
    created = store.execute("createCollection", {"name": "Other"})
    assert created["collectionId"] == before["collectionId"]
    assert created["scenes"] == edited["scenes"]
    assert created["revision"] == before["revision"] + 1
    assert SceneStore(*database, NAMES).load() == created
    assert store.can_undo and store.can_redo
    assert store.execute("redo", {})["scenes"] == later["scenes"]
    assert store.execute("undo", {})["collections"] == created["collections"]
    other = created["collections"][-1]["id"]
    active = store.execute("activateCollection", {"id": other})
    assert active["collectionId"] == other and other != before["collectionId"]
    assert not store.can_undo and not store.can_redo
    assert SceneStore(*database, NAMES).load() == active


def test_failed_collection_creation_leaves_no_orphan_or_history_change(store, database: tuple[Path, str]):
    before = store.execute("createScene", {"name": "Stage"})
    with closing(sqlite3.connect(database[0])) as db, db:
        db.execute("""CREATE TRIGGER reject BEFORE UPDATE ON scene_workspaces
            BEGIN SELECT RAISE(ABORT, 'rejected'); END""")
        with pytest.raises(sqlite3.IntegrityError):
            store.execute("createCollection", {"name": "Other"})
        assert {row[0] for row in db.execute("SELECT id FROM scene_collections")} == {
            before["collectionId"],
            store.room_document["collectionId"],
        }
    assert SceneStore(*database, NAMES).load() == before
    assert store.can_undo and not store.can_redo


def test_failed_commit_leaves_history_and_document_untouched(store, database: tuple[Path, str]):
    before = store.execute("createScene", {"name": "Extra"})
    with closing(sqlite3.connect(database[0])) as db, db:
        db.execute("""CREATE TRIGGER reject BEFORE UPDATE ON scene_workspaces
            BEGIN SELECT RAISE(ABORT, 'rejected'); END""")
        with pytest.raises(sqlite3.IntegrityError):
            store.execute("undo", {})
        assert store.can_undo and not store.can_redo
        assert SceneStore(*database, NAMES).load() == before
        db.execute("DROP TRIGGER reject")
    assert len(store.execute("undo", {})["scenes"]) == 2


def test_other_writer_cannot_be_overwritten_by_stale_history(store, database: tuple[Path, str]):
    store.execute("createScene", {"name": "Extra"})
    second = SceneStore(*database, NAMES)
    newer = second.execute("createScene", {"name": "New"})
    with pytest.raises(ValueError, match="^conflict$"):
        store.execute("undo", {})
    assert store.load() == newer and not store.can_undo


def test_disable_automatic_persists_on_air_scene_without_changing_history(store, database: tuple[Path, str]):
    doc = store.load()
    camera = doc["scenes"][1]["id"]
    with pytest.raises(ValueError, match="^not_found$"):
        store.execute("setAutomatic", {"enabled": False, "baseId": "missing"})
    assert store.load() == doc
    manual = store.execute("setAutomatic", {"enabled": False, "baseId": camera})
    assert manual["baseId"] == camera and not manual["automatic"]
    assert manual["revision"] == doc["revision"] + 1 and not store.can_undo
    assert SceneStore(*database, NAMES).load() == manual
    other = create_and_activate(store, "Alt")
    assert not other["automatic"] and other["baseId"] != camera
    original = store.execute("activateCollection", {"id": doc["collectionId"]})
    assert original["baseId"] == camera


def test_nested_references_delete_cascade_and_history(store):
    media, camera = store.load()["scenes"]
    args = {"sceneId": camera["id"], "kind": "scene", "sourceId": media["id"], "name": "Inset"}
    before = store.execute("addLayer", args)
    with pytest.raises(ValueError, match="^cycle$"):
        store.execute("addLayer", args | {"sceneId": media["id"], "sourceId": camera["id"]})
    with pytest.raises(ValueError, match="^replacement_required$"):
        store.execute("deleteScene", {"id": media["id"], "replacementId": ""})
    assert store.load() == before
    after = store.execute("deleteScene", {"id": media["id"], "replacementId": camera["id"]})
    assert after["scenes"] == [camera] and not after["mediaId"] and after["baseId"] == camera["id"]
    with pytest.raises(ValueError, match="^replacement_required$"):
        store.execute("deleteScene", {"id": camera["id"], "replacementId": ""})
    restored = store.execute("undo", {})
    assert restored["scenes"] == before["scenes"] and restored["mediaId"] == media["id"]
    assert not store.execute("redo", {})["mediaId"]


def test_transition_overrides_copy_with_distinct_layers_and_clear_to_inherit(store):
    media = store.load()["scenes"][0]
    default = {"kind": "cut", "duration": 0}
    override = {"kind": "merge", "duration": 10000}
    store.execute("setTransition", {"id": "", "transition": default})
    store.execute("setTransition", {"id": media["id"], "transition": override})
    duplicate = store.execute("duplicateScene", {"id": media["id"]})["scenes"][-1]
    assert duplicate["transition"] == override
    assert duplicate["layers"][0]["id"] != media["layers"][0]["id"]
    key = duplicate["id"]
    store.execute("renameScene", {"id": key, "name": "Moved"})
    store.execute("moveScene", {"id": key, "index": 0})
    doc = store.execute("setTransition", {"id": key, "transition": None})
    assert doc["scenes"][0]["name"] == "Moved" and doc["scenes"][0]["transition"] is None
    assert doc["transition"] == default and doc["scenes"][1]["transition"] == override
    with pytest.raises(ValueError):
        store.execute("setTransition", {"id": key, "transition": default | {"duration": 50}})
    assert store.execute("undo", {})["scenes"][0]["transition"] == override


def test_visual_crop_preserves_source_framing_through_history_and_reopen(store, database: tuple[Path, str]):
    scene = store.load()["scenes"][0]
    layer = scene["layers"][0]
    target = dict(sceneId=scene["id"], id=layer["id"])
    basis = layer["crop"] | dict(top=0.125)
    store.execute("updateLayer", target | dict(crop=basis))
    crop = basis | dict(left=0.25, beforeFit=basis)
    saved = store.execute("updateLayer", target | dict(x=0.25, width=0.75, crop=crop))
    assert store.execute("undo", {})["scenes"][0]["layers"][0] == layer | dict(crop=basis)
    assert store.execute("redo", {})["scenes"] == saved["scenes"]
    assert SceneStore(*database, NAMES).load()["scenes"][0]["layers"][0]["crop"] == crop


def test_layer_order_lock_noop_and_forked_history(store):
    scene = store.load()["scenes"][0]
    args = {"sceneId": scene["id"]}
    added = store.execute("addLayer", args | {"kind": "content", "sourceId": "content", "name": "Top"})
    layer = added["scenes"][0]["layers"][-1]
    args["id"] = layer["id"]
    moved = store.execute("moveLayer", args | {"index": 0})
    assert moved["scenes"][0]["layers"][0] == layer
    locked = store.execute("updateLayer", args | {"locked": True, "rotation": 90})
    with pytest.raises(ValueError, match="^locked$"):
        store.execute("updateLayer", args | {"rotation": 45})
    assert store.execute("updateLayer", args | {"locked": True}) == locked
    store.execute("removeLayer", args)
    store.execute("undo", {})
    assert store.can_redo
    hidden = store.execute("updateLayer", args | {"visible": False})
    assert not hidden["scenes"][0]["layers"][0]["visible"] and not store.can_redo
    with pytest.raises(ValueError, match="^history_empty$"):
        store.execute("redo", {})


@pytest.mark.parametrize(
    "uri",
    [
        "rtsp://operator:private@host/path",
        "rtsp://host/stream?api%5Fkey=private",
        "rtsp://host/live?track=1;password=private",
        "rtsp://host/live/pass%77ord=private",
        "rtsp://host:99999/path",
        "rtsp://[invalid",
        "http://host/path",
        "rtsp://host/#private",
    ],
)
def test_camera_rejects_unsafe_endpoints_without_exposing_values(store, database, uri):
    camera = CAMERA | {"kind": "rtsp", "deviceId": "", "uri": uri}
    with pytest.raises(ValueError, match="^invalid$"):
        store.execute("saveCamera", {"camera": camera, "adding": False})
    assert not store.load()["cameras"] and b"private" not in database[0].read_bytes()


MODE = dict(
    width=1920,
    height=1080,
    fpsNumerator=30000,
    fpsDenominator=1001,
    mediaType="video/x-raw",
    pixelFormat="NV12",
    nativeFormat="",
)


def test_camera_formats_and_physical_device_identity(store):
    camera = CAMERA | {"mode": MODE}
    doc = store.execute("saveCamera", {"camera": camera, "adding": False})
    assert not store.can_undo
    with pytest.raises(ValueError, match="^duplicate_device$"):
        store.execute("saveCamera", {"camera": camera | {"id": "other"}, "adding": False})
    with pytest.raises(ValueError, match="^invalid$"):
        store.execute("saveCamera", {"camera": camera | {"password": "private"}, "adding": False})
    assert store.load() == doc
    network = CAMERA | {
        "id": "ip",
        "kind": "rtsp",
        "deviceId": "",
        "uri": "rtsps://[::1]:8554/live?channel=1",
        "credentialRef": "a" * 32,
    }
    saved = store.execute("saveCamera", {"camera": network, "adding": False})
    assert saved["cameras"] == [camera, network]


def test_utf8_catalog_budget_rejects_oversized_camera_before_publication(store):
    mode = MODE | {"nativeFormat": "🎥" * 4096}
    for index in range(128):
        camera = CAMERA | {"id": str(index), "deviceId": str(index), "mode": mode}
        try:
            doc = store.execute("saveCamera", {"camera": camera, "adding": False})
        except ValueError as exc:
            assert str(exc) == "limit" and 0 < index < 128
            assert len(store.load()["cameras"]) == index
            return
        assert len(encode({"type": "scenes", "document": doc})) < 4 * 1024 * 1024
    pytest.fail("Catalog did not enforce the encoded byte limit")


def test_corrupt_replacement_rolls_back_deletion(store, database):
    first = store.load()
    second = create_and_activate(store, "Other")
    with closing(sqlite3.connect(database[0])) as db, db:
        db.execute("UPDATE scene_collections SET document='{}' WHERE id=?", (first["collectionId"],))
    with pytest.raises(ValueError, match="^corrupt$"):
        store.execute("deleteCollection", {"id": first["collectionId"]})
    assert store.load() == second


def test_reapplying_qml_geometry_keeps_revision_and_redo(store):
    doc = store.load()
    scene = doc["scenes"][0]
    layer = scene["layers"][0]
    args = {"sceneId": scene["id"], "id": layer["id"]}
    store.execute("updateLayer", args | {"x": 0.75})
    restored = store.execute("undo", {})
    reapplied = store.execute("updateLayer", args | {"x": 0.0, "width": 1.0})
    assert reapplied == restored and store.can_redo and not store.can_undo


def test_switch_to_collection_deleted_by_another_writer_requires_reload(store, database: tuple[Path, str]):
    first = store.load()
    created = store.execute("createCollection", {"name": "Other"})
    second_id = created["collections"][-1]["id"]
    writer = SceneStore(*database, NAMES)
    writer.execute("activateCollection", {"id": second_id})
    writer.execute("deleteCollection", {"id": first["collectionId"]})
    with pytest.raises(ValueError, match="^conflict$"):
        store.execute("activateCollection", {"id": second_id})


def test_profile_removal_retires_camera_logins_only_after_commit(store, database, monkeypatch):
    path, profile = database
    doc = store.load()
    ref = "a" * 32
    camera = dict(CAMERA, kind="rtsp", deviceId="", uri="rtsp://host/live", credentialRef=ref)
    store.execute("saveCamera", dict(camera=camera, adding=False, collectionId=doc["collectionId"]))
    retired = []
    with closing(ProfileRepository(path)) as profiles:

        def discard(key, token):
            retired.append((key, token, key in profiles.load_catalog()))

        monkeypatch.setattr(vault, "discard", discard)
        execute(profiles, Command("remove", profile))
    assert retired == [(profile, ref, False)]


ONVIF = dict(protocol="onvif", endpoint="https://camera/ptz", profileToken="", credentialRef="")
PRESET: dict = dict(id="view:1", name="View", remoteToken="wide", position=None)
ACTION = dict(presetId=PRESET["id"], timeoutMs=4000, onTimeout="keep_current")
PTZ_CAMERA = CAMERA | dict(ptz=ONVIF, presets=[PRESET])
DELETE = dict(cameraId=CAMERA["id"], presetId=PRESET["id"])


def add_camera(store: SceneStore, camera: dict = PTZ_CAMERA) -> dict:
    return store.execute(
        "saveCamera", dict(camera=camera, adding=True, sceneId=store.load()["baseId"], name=camera["name"])
    )


@pytest.mark.parametrize(
    "camera",
    [
        PTZ_CAMERA,
        PTZ_CAMERA | dict(kind="rtsp", deviceId="", uri="rtsp://camera/live", credentialRef="a" * 32),
    ],
)
def test_camera_image_survives_capture_changes_and_collection_switches(
    store, database: tuple[Path, str], camera
):
    initial = add_camera(store, camera)
    reset = dict(cameraId=camera["id"], image={})
    assert store.execute("saveCameraImage", reset) == initial
    args = dict(cameraId=camera["id"], image=dict(enabled=False, brightness=-20, sharpness=45))
    saved = store.execute("saveCameraImage", args)
    assert saved["revision"] == initial["revision"] + 1
    assert store.execute("saveCameraImage", args) == saved
    image = saved["cameras"][0]["image"]
    assert args["image"].items() <= image.items() and image["contrast"] == 0
    assert saved["cameras"] == [camera | {"image": image}]
    updated = camera | ({"mode": MODE} if camera["kind"] == "local" else {"transport": "udp"})
    draft = updated | {"image": image} if camera["kind"] == "local" else updated
    store.execute("saveCamera", dict(camera=draft, adding=False))
    with pytest.raises(ValueError, match="^conflict$"):
        store.execute("saveCamera", dict(camera=updated | {"image": {}}, adding=False))
    other = create_and_activate(store, "Other")
    assert other["cameras"] == [updated | {"image": image}]
    reopened = SceneStore(*database, NAMES)
    assert reopened.load() == other
    restored = reopened.execute("activateCollection", dict(id=initial["collectionId"]))
    assert restored["cameras"] == other["cameras"]
    assert reopened.execute("saveCameraImage", reset)["cameras"] == [updated]


def test_camera_image_is_shared_outside_both_editor_histories(store):
    add_camera(store)
    store.execute("createScene", dict(name="Extra"), room=True)
    store.execute("undo", {})
    args = dict(cameraId=CAMERA["id"], image={"gamma": 15})
    room = store.execute("saveCameraImage", args, room=True)
    assert store.can_redo and not store.can_undo and store.room_can_undo
    assert room["cameras"][0]["image"]["gamma"] == 15
    assert store.execute("redo", {})["cameras"] == room["cameras"]
    assert store.execute("undo", {}, room=True)["cameras"] == room["cameras"]
    assert not store.room_can_undo


def test_camera_image_rejects_invalid_or_stale_writes_without_losing_history(
    store, database: tuple[Path, str]
):
    before = add_camera(store)
    args = dict(cameraId=CAMERA["id"], image={"contrast": 10})
    with pytest.raises(ValueError, match="^not_found$"):
        store.execute("saveCameraImage", args | {"cameraId": "unknown"})
    for invalid in ({"cameraId": CAMERA["id"]}, args | {"image": {"hue": True}}, args | {"image": None}):
        with pytest.raises(ValueError, match="^invalid$"):
            store.execute("saveCameraImage", invalid)
    assert store.load() == before
    writer = SceneStore(*database, NAMES)
    saved = writer.execute("saveCameraImage", args)
    with pytest.raises(ValueError, match="^conflict$"):
        store.execute("saveCameraImage", args | {"image": {}})
    assert store.app_document == before
    assert store.load() == saved
    assert store.execute("undo", {})["cameras"] == saved["cameras"]


def test_corrupt_camera_image_is_never_published(store, database):
    previous = add_camera(store)
    with closing(sqlite3.connect(database[0])) as db, db:
        db.execute(
            "UPDATE scene_workspaces SET catalog=json_set(catalog, '$.cameras[0].image', "
            "json_object('sharpness', 101)) WHERE profile_id=?",
            (database[1],),
        )
    with pytest.raises(ValueError, match="^corrupt$"):
        store.load()
    assert store.app_document == previous and store.can_undo


def test_failed_camera_image_write_preserves_both_editors(store, database: tuple[Path, str]):
    add_camera(store)
    store.execute("createScene", dict(name="Extra"), room=True)
    store.execute("undo", {}, room=True)
    args = dict(cameraId=CAMERA["id"], image={"hue": -90})
    app = store.execute("saveCameraImage", args)
    room = store.room_document
    with closing(sqlite3.connect(database[0])) as db, db:
        db.execute("""CREATE TRIGGER reject BEFORE UPDATE ON scene_workspaces
            BEGIN SELECT RAISE(ABORT, 'rejected'); END""")
        with pytest.raises(sqlite3.IntegrityError):
            store.execute("saveCameraImage", args | {"image": {}}, room=True)
    assert store.app_document == app and store.room_document == room
    assert store.can_undo and store.room_can_redo
    assert SceneStore(*database, NAMES).load() == app


def test_entry_actions_require_a_reachable_camera_but_allow_detaching_and_clearing(store):
    doc = add_camera(store)
    key = doc["scenes"][1]["id"]
    args = dict(id=key, entryActions=[ACTION])
    with pytest.raises(ValueError, match="^not_found$"):
        store.execute("setEntryActions", args)
    nested = store.execute("addLayer", dict(sceneId=key, kind="scene", sourceId=doc["baseId"], name="Stage"))
    layer = nested["scenes"][1]["layers"][0]
    store.execute("setEntryActions", args)
    detached = store.execute("removeLayer", dict(sceneId=key, id=layer["id"]))
    assert detached["scenes"][1]["entryActions"] == [ACTION]
    with pytest.raises(ValueError, match="^not_found$"):
        store.execute("setEntryActions", dict(id=key, entryActions=[ACTION | dict(timeoutMs=1234)]))
    assert not store.execute("setEntryActions", dict(id=key, entryActions=[]))["scenes"][1]["entryActions"]


def test_preset_commands_and_entry_action_history(store, database: tuple[Path, str]):
    camera = CAMERA | {"ptz": ONVIF}
    doc = add_camera(store, camera)
    key = doc["baseId"]
    added = store.execute("savePreset", dict(cameraId=camera["id"], preset=PRESET | {"id": ""}))
    (preset,) = added["cameras"][0]["presets"]
    assert preset["id"]
    action = ACTION | {"presetId": preset["id"]}
    applied = store.execute("setEntryActions", dict(id=key, entryActions=[action]))
    assert SceneStore(*database, NAMES).load() == applied
    renamed = preset | {"name": "Wide"}
    store.execute("savePreset", dict(cameraId=camera["id"], preset=renamed))
    undone = store.execute("undo", {})
    assert undone["scenes"] == doc["scenes"]
    assert undone["cameras"][0]["presets"] == [renamed]
    assert store.execute("redo", {})["scenes"] == applied["scenes"]
    deleted = store.execute("deletePreset", dict(cameraId=camera["id"], presetId=preset["id"]))
    assert not deleted["cameras"][0]["presets"]
    assert not deleted["scenes"][0].get("entryActions")
    assert SceneStore(*database, NAMES).load() == deleted
    assert len(store.execute("undo", {})["scenes"][0]["layers"]) == 1
    assert not store.can_undo
    assert not store.execute("redo", {})["scenes"][0].get("entryActions")


def test_inactive_actions_require_explicit_preset_deletion(store, database: tuple[Path, str]):
    doc = add_camera(store)
    store.execute("setEntryActions", dict(id=doc["baseId"], entryActions=[ACTION]))
    create_and_activate(store, "Second")
    edited = store.execute("saveCamera", dict(camera=CAMERA | {"name": "Changed"}, adding=False))
    assert edited["cameras"] == [PTZ_CAMERA | {"name": "Changed"}]
    with pytest.raises(ValueError, match="^conflict$"):
        store.execute("saveCamera", dict(camera=PTZ_CAMERA | {"presets": []}, adding=False))
    assert SceneStore(*database, NAMES).load() == edited
    deleted = store.execute("deletePreset", DELETE)
    assert deleted["scenes"] == edited["scenes"] and not store.can_undo
    restored = store.execute("activateCollection", {"id": doc["collectionId"]})
    assert not restored["scenes"][0].get("entryActions")


@pytest.fixture
def linked_collections(store):
    first = add_camera(store)
    store.execute("setEntryActions", dict(id=first["baseId"], entryActions=[ACTION]))
    other = create_and_activate(store, "Other")
    key = other["scenes"][1]["id"]
    return store.execute("setEntryActions", dict(id=key, entryActions=[ACTION]))


def test_preset_deletion_cascades_only_matching_actions_in_one_revision(
    store, database: tuple[Path, str], linked_collections
):
    operator = OperatorStore(*database)
    operator.set_picture(PRESET["id"], "delete")
    operator.set_picture("other", "keep")
    operator.set_window(PRESET["id"], "geometry")
    other = PRESET | dict(id="other")
    second = PTZ_CAMERA | dict(id="rear", name="Rear", deviceId="rear", presets=[other])
    third = create_and_activate(store, "Third")
    key = third["scenes"][1]["id"]
    store.execute("saveCamera", dict(camera=second, adding=True, sceneId=key, name="Rear"))
    kept = ACTION | dict(presetId=other["id"], timeoutMs=900, onTimeout="take_anyway")
    store.execute("setEntryActions", dict(id=key, entryActions=[ACTION, kept]))
    before = store.execute("duplicateScene", dict(id=key))
    with pytest.raises(ValueError, match="^not_found$"):
        store.execute("deletePreset", DELETE | dict(cameraId=second["id"]))
    result = store.execute("deletePreset", DELETE)
    assert result["revision"] == before["revision"] + 1
    assert operator.load()["pictures"] == {"other": "keep"}
    assert operator.load()["windows"] == {PRESET["id"]: "geometry"}
    assert result["cameras"] == [PTZ_CAMERA | dict(presets=[]), second]
    assert [scene.get("entryActions") for scene in result["scenes"][1:]] == [[kept], [kept]]
    reopened = SceneStore(*database, NAMES)
    assert reopened.load() == result
    for collection in linked_collections["collections"]:
        restored = reopened.execute("activateCollection", dict(id=collection["id"]))
        assert all(not scene.get("entryActions") for scene in restored["scenes"])


def test_deleted_preset_cannot_return_through_undo_or_redo(store, linked_collections):
    key = linked_collections["scenes"][1]["id"]
    store.execute("renameScene", dict(id=key, name="Stage"))
    store.execute("duplicateScene", dict(id=key))
    store.execute("undo", {})
    store.execute("deletePreset", DELETE)
    store.execute("savePreset", dict(cameraId=CAMERA["id"], preset=PRESET | dict(remoteToken="new")))
    undone = store.execute("undo", {})
    assert undone["scenes"][1]["name"] == linked_collections["scenes"][1]["name"]
    assert not undone["scenes"][1].get("entryActions") and not store.can_undo
    assert store.execute("redo", {})["scenes"][1]["name"] == "Stage"
    redone = store.execute("redo", {})
    assert len(redone["scenes"]) == 3 and not store.can_redo
    assert all(not scene.get("entryActions") for scene in redone["scenes"])


def test_preset_only_referenced_in_history_leaves_unaffected_collections_untouched(store, database):
    first = add_camera(store)
    second = create_and_activate(store, "Second")
    key = second["scenes"][1]["id"]
    store.execute("setEntryActions", dict(id=key, entryActions=[ACTION]))
    store.execute("undo", {})
    assert store.can_redo
    with closing(sqlite3.connect(database[0])) as db, db:
        db.execute("""CREATE TRIGGER reject BEFORE UPDATE ON scene_collections
            BEGIN SELECT RAISE(ABORT, 'unexpected write'); END""")
        deleted = store.execute("deletePreset", DELETE)
    assert not store.can_undo and not store.can_redo
    assert deleted["scenes"] == second["scenes"] and not deleted["cameras"][0]["presets"]
    assert store.execute("activateCollection", dict(id=first["collectionId"]))["scenes"] == first["scenes"]


def test_failed_preset_deletion_rolls_back_collections_and_history(
    store, database: tuple[Path, str], linked_collections
):
    key = linked_collections["scenes"][1]["id"]
    store.execute("renameScene", dict(id=key, name="Stage"))
    before = store.execute("undo", {})
    operator = OperatorStore(*database)
    operator.set_picture(PRESET["id"], "keep")
    with closing(sqlite3.connect(database[0])) as db, db:
        db.execute("""CREATE TRIGGER reject BEFORE UPDATE ON scene_workspaces
            BEGIN SELECT RAISE(ABORT, 'rejected'); END""")
        with pytest.raises(sqlite3.IntegrityError):
            store.execute("deletePreset", DELETE)
        db.execute("DROP TRIGGER reject")
    reopened = SceneStore(*database, NAMES)
    assert reopened.load() == before
    assert operator.load()["pictures"] == {PRESET["id"]: "keep"}
    assert store.can_undo and store.can_redo
    assert store.execute("redo", {})["scenes"][1]["entryActions"] == [ACTION]
    first = store.execute("activateCollection", dict(id=before["collections"][0]["id"]))
    assert first["scenes"][0]["entryActions"] == [ACTION]


def test_concurrent_edit_during_inactive_encoding_wins(
    store, database: tuple[Path, str], linked_collections, monkeypatch
):
    writer = SceneStore(*database, NAMES)
    writer.load()
    active = linked_collections["baseId"]

    def encode_with_edit(document, cameras, *, room=False):
        if not room and document["baseId"] != active:
            writer.execute("renameCollection", dict(name="Concurrent"))
        return encode_collection(document, cameras, room=room)

    monkeypatch.setattr(scene_store, "encode_collection", encode_with_edit)
    with pytest.raises(ValueError, match="^conflict$"):
        store.execute("deletePreset", DELETE)
    assert store.can_undo
    committed = store.load()
    assert committed == writer.load()
    assert committed["cameras"] == [PTZ_CAMERA]


def test_cold_preset_deletion_encodes_without_holding_the_write_lock(
    database: tuple[Path, str], linked_collections, monkeypatch
):
    def encode_while_another_writer_can_start(document, cameras, *, room=False):
        with closing(sqlite3.connect(database[0], timeout=0)) as db, db:
            db.execute("BEGIN IMMEDIATE")
        return encode_collection(document, cameras, room=room)

    monkeypatch.setattr(scene_store, "encode_collection", encode_while_another_writer_can_start)
    deleted = SceneStore(*database, NAMES).execute("deletePreset", DELETE)
    assert deleted["revision"] == linked_collections["revision"] + 1


def test_corrupt_inactive_collection_prevents_preset_deletion(store, database, linked_collections):
    first = linked_collections["collections"][0]["id"]
    with closing(sqlite3.connect(database[0])) as db, db:
        db.execute("UPDATE scene_collections SET document='{}' WHERE id=?", (first,))
    with pytest.raises(ValueError, match="^corrupt$"):
        store.execute("deletePreset", DELETE)
    assert store.load() == linked_collections and store.can_undo


def test_profile_removal_retires_distinct_stream_and_ptz_refs_once(store, database):
    path, profile = database
    camera = CAMERA | dict(kind="rtsp", deviceId="", uri="rtsp://camera/live", credentialRef="a" * 32)
    for key in ("a", "b"):
        binding = ONVIF | {"credentialRef": key * 32}
        store.execute("saveCamera", dict(camera=camera | dict(id=key, ptz=binding), adding=False))
    with closing(ProfileRepository(path)) as profiles:
        assert sorted(profiles.remove(profile)) == ["a" * 32, "b" * 32]


def test_public_encoders_match_committed_snapshot_and_validate_before_encoding(store):
    camera = PTZ_CAMERA
    saved = add_camera(store)
    doc = store.execute("setEntryActions", dict(id=saved["baseId"], entryActions=[ACTION]))
    catalog = {key: doc[key] for key in ("collectionId", "collections", "automatic", "cameras")}
    collection = {
        key: doc[key] for key in ("scenes", "baseId", "programId", "programEnabled", "mediaId", "transition")
    }
    assert json.loads(encode_catalog(catalog)) == catalog
    assert json.loads(encode_collection(collection, [camera])) == collection
    with pytest.raises(ValueError, match="^not_found$"):
        encode_collection(collection, [CAMERA])
    with pytest.raises(ValueError, match="^limit$"):
        encode_catalog(
            catalog
            | {
                "cameras": [
                    camera
                    | {"presets": [PRESET | {"id": str(i), "remoteToken": "🎥" * 512} for i in range(512)]}
                ]
            }
        )


def test_stale_preset_deletion_cannot_overwrite_another_writers_actions(store, database: tuple[Path, str]):
    saved = add_camera(store)
    writer = SceneStore(*database, NAMES)
    committed = writer.execute("setEntryActions", dict(id=saved["baseId"], entryActions=[ACTION]))
    with pytest.raises(ValueError, match="^conflict$"):
        store.execute("deletePreset", DELETE)
    assert store.load() == committed


def test_seeded_sources_are_named_after_their_content_not_their_scene(database: tuple[Path, str]):
    labels = {"content": "Shown content", "participants": "Speakers in the part"}
    store = SceneStore(*database, NAMES, source_names=(labels["content"], labels["participants"]))
    documents = [store.load(), store.room_document, create_and_activate(store, "Other")]
    for document in documents:
        layers = [layer for scene in document["scenes"] for layer in scene["layers"]]
        assert layers and all(layer["name"] == labels[layer["kind"]] for layer in layers)


def test_room_seed_is_private_persistent_and_independent_of_app_collection(database: tuple[Path, str]):
    names = ("Speakers", "Slides", "Overlay")
    store = SceneStore(*database, NAMES, room_names=names)
    app = store.load()
    room = store.room_document
    assert app == store.app_document and app.keys() == room.keys()
    assert room["collectionId"] not in {c["id"] for c in app["collections"]}
    assert {c["id"] for c in room["collections"]} == {room["collectionId"]}
    participants, media, pip = room["scenes"]
    assert tuple(scene["name"] for scene in room["scenes"]) == names
    assert room["automatic"] and room["mediaId"] == media["id"]
    assert room["baseId"] == room["programId"] == participants["id"]
    assert not room["programEnabled"]
    for scene in room["scenes"]:
        assert UUID(scene["id"]).hex == scene["id"]
        for layer in scene["layers"]:
            assert UUID(layer["id"]).hex == layer["id"]
            assert layer["kind"] == layer["sourceId"]
    (speaker,) = participants["layers"]
    (content,) = media["layers"]
    assert speaker["kind"] == "participants" and content["kind"] == "content"
    assert speaker["width"] == speaker["height"] == content["width"] == content["height"] == 1
    background, inset = pip["layers"]
    assert background["kind"] == "content" and inset["kind"] == "participants"
    for offset, size in (("x", "width"), ("y", "height")):
        assert 0.5 < inset[offset] < inset[offset] + inset[size] <= 1
    with pytest.raises(ValueError):
        store.execute("activateCollection", {"id": room["collectionId"]})
    edited = store.execute("deleteScene", dict(id=pip["id"], replacementId=""), room=True)
    other = create_and_activate(store, "Other")
    assert store.room_can_undo
    reopened = SceneStore(*database, NAMES)
    assert reopened.load() == other
    assert reopened.room_document == edited | {"revision": other["revision"]}
    assert not reopened.room_can_undo


def test_room_and_app_histories_keep_independent_live_choices(store, database: tuple[Path, str]):
    app = store.execute("createScene", dict(name="App"))
    room = store.execute("createScene", dict(name="Room"), room=True)
    base = room["scenes"][2]["id"]
    store.execute("setRoutes", dict(baseId=base), room=True)
    store.execute("setAutomatic", dict(enabled=False), room=True)
    assert store.app_document["automatic"]
    assert store.execute("undo", {})["scenes"] != app["scenes"]
    assert store.can_redo and store.room_can_undo
    undone = store.execute("undo", {}, room=True)
    assert not undone["automatic"] and undone["baseId"] == undone["programId"] == base
    assert not store.room_can_undo and store.room_can_redo
    assert store.execute("redo", {})["scenes"] == app["scenes"]
    store.execute("setTransition", dict(id="", transition=dict(kind="cut", duration=0)))
    redone = store.execute("redo", {}, room=True)
    assert redone["scenes"] == room["scenes"] and redone["transition"] == room["transition"]
    assert redone["baseId"] == redone["programId"] == base
    assert store.room_document == redone and not redone["automatic"]
    assert store.app_document == app | {
        "revision": redone["revision"],
        "transition": dict(kind="cut", duration=0),
    }
    reopened = SceneStore(*database, NAMES)
    assert reopened.load() == store.app_document
    assert reopened.room_document == redone


def test_room_graph_rejects_foreign_sources_cycles_and_app_controls(store):
    app = store.load()
    room = store.room_document
    base, media = room["baseId"], room["mediaId"]
    layer = dict(sceneId=media, name="Inset", kind="scene", sourceId=base)
    before = store.execute("addLayer", layer, room=True)
    with pytest.raises(ValueError, match="^cycle$"):
        store.execute("addLayer", layer | dict(sceneId=base, sourceId=media), room=True)
    for action, args in (
        ("addLayer", layer | dict(sourceId=app["baseId"], name="App")),
        ("createCollection", dict(name="Hidden")),
        ("activateCollection", dict(id=app["collectionId"])),
        ("deleteCollection", dict(id=app["collectionId"])),
        ("renameCollection", dict(name="Hidden")),
        ("setPart", dict(id=base, enabled=True)),
        ("setProgramEnabled", dict(enabled=True)),
        ("setRoutes", dict(baseId=base, programId=media)),
        ("setAutomatic", dict(enabled=False, baseId=base, programId=media)),
    ):
        with pytest.raises(ValueError):
            store.execute(action, args, room=True)
    for source in (layer, layer | dict(kind="participants", sourceId="participants")):
        with pytest.raises(ValueError):
            store.execute("addLayer", source | dict(sceneId=app["baseId"]), room=False)
    assert store.load() == app | {"revision": before["revision"]}
    assert store.room_document == before
    added = store.execute(
        "addLayer", layer | dict(kind="participants", sourceId="participants", name="Remote"), room=True
    )
    assert added["scenes"][1]["layers"][-1]["sourceId"] == "participants"


@pytest.mark.parametrize("from_room", [True, False])
def test_shared_preset_cleanup_commits_both_histories_or_neither(
    store, database: tuple[Path, str], from_room
):
    app = store.load()
    room = store.room_document
    args = dict(adding=True, sceneId=room["baseId"], camera=PTZ_CAMERA, name="Shared")
    with pytest.raises(ValueError, match="^conflict$"):
        store.execute("saveCamera", args | dict(collectionId=app["collectionId"]), room=True)
    store.execute("saveCamera", args | dict(collectionId=room["collectionId"]), room=True)
    assert store.app_document["cameras"] == [PTZ_CAMERA] and not store.can_undo
    store.execute(
        "addLayer", dict(sceneId=app["baseId"], name="Shared", kind="camera", sourceId=CAMERA["id"])
    )
    for is_room, doc in ((False, app), (True, room)):
        key = doc["baseId"]
        store.execute("setEntryActions", dict(id=key, entryActions=[ACTION]), room=is_room)
        store.execute("renameScene", dict(id=key, name="Updated"), room=is_room)
        store.execute("duplicateScene", dict(id=key), room=is_room)
        store.execute("undo", {}, room=is_room)
    before = store.app_document, store.room_document
    with closing(sqlite3.connect(database[0])) as db, db:
        db.execute("""CREATE TRIGGER reject BEFORE UPDATE ON scene_workspaces
            BEGIN SELECT RAISE(ABORT, 'rejected'); END""")
        with pytest.raises(sqlite3.IntegrityError):
            store.execute("deletePreset", DELETE, room=from_room)
        db.execute("DROP TRIGGER reject")
    assert (store.load(), store.room_document) == before
    assert store.can_redo and store.room_can_redo
    deleted = store.execute("deletePreset", DELETE, room=from_room)
    assert deleted["revision"] == before[0]["revision"] + 1
    reopened = SceneStore(*database, NAMES)
    assert reopened.load() == store.app_document
    assert reopened.room_document == store.room_document
    for doc in (store.app_document, store.room_document):
        assert not doc["cameras"][0]["presets"]
        assert not doc["scenes"][0].get("entryActions")
    store.execute("savePreset", dict(cameraId=CAMERA["id"], preset=PRESET))
    for is_room, doc in ((True, room), (False, app)):
        undone = store.execute("undo", {}, room=is_room)
        assert undone["scenes"][0]["name"] == doc["scenes"][0]["name"]
        store.execute("redo", {}, room=is_room)
        redone = store.execute("redo", {}, room=is_room)
        assert len(redone["scenes"]) == len(doc["scenes"]) + 1
        assert all(not scene.get("entryActions") for scene in redone["scenes"])


def test_stale_room_editor_cannot_overwrite_an_app_edit(store, database: tuple[Path, str]):
    before = store.execute("createScene", dict(name="Room"), room=True)
    writer = SceneStore(*database, NAMES)
    committed = writer.execute("createScene", dict(name="App"))
    with pytest.raises(ValueError, match="^conflict$"):
        store.execute("undo", {}, room=True)
    assert store.room_document == before and store.room_can_undo
    assert store.load() == committed
    assert store.room_document == writer.room_document
    assert store.room_can_undo
    store.execute("undo", {}, room=True)
    assert store.app_document["scenes"] == committed["scenes"]


def test_existing_workspace_seeds_the_room_once_on_concurrent_open(store, database: tuple[Path, str]):
    path, profile = database
    first = add_camera(store)
    store.execute("setAutomatic", {"enabled": False})
    expected = store.execute("setProgramEnabled", {"enabled": True})
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "DELETE FROM scene_collections WHERE profile_id=? AND id=?",
            (profile, store.room_document["collectionId"]),
        )

    def reopen(label: str):
        other = SceneStore(path, profile, NAMES, room_names=(label, "Slides", "Overlay"))
        return other.load(), other.room_document

    with ThreadPoolExecutor(max_workers=2) as workers:
        left, right = workers.map(reopen, ("A", "B"))
    assert left == right
    app, room = left
    assert app == expected and room["cameras"] == first["cameras"]
    assert room["automatic"] and not room["programEnabled"]
    assert room["scenes"][0]["name"] in {"A", "B"}
    assert OperatorStore(path, profile).enabled()


def test_corrupt_room_is_never_reseeded_or_published(store, database):
    previous = store.execute("createScene", dict(name="Custom"), room=True)
    with closing(sqlite3.connect(database[0])) as db, db:
        db.execute("UPDATE scene_collections SET document='{}' WHERE id=?", (previous["collectionId"],))
    with pytest.raises(ValueError, match="^corrupt$"):
        store.load()
    assert store.room_document == previous and store.room_can_undo
    with closing(sqlite3.connect(database[0])) as db:
        row = db.execute(
            "SELECT document FROM scene_collections WHERE id=?", (previous["collectionId"],)
        ).fetchone()
        assert row == ("{}",)


def test_both_collection_budgets_and_shared_catalog_fit_one_scene_command():
    mode = MODE | {"nativeFormat": "🎥" * 1750}
    cameras = [
        PTZ_CAMERA | dict(id=str(i), deviceId=str(i), mode=mode, presets=[PRESET | dict(id=str(i))])
        for i in range(128)
    ]
    catalog = dict(collections=[dict(id="a", name="A")], collectionId="a", automatic=True, cameras=cameras)
    encode_catalog(catalog)
    app, room = fresh(NAMES, []), fresh_room(NAMES)
    actions = [ACTION | dict(presetId=str(i)) for i in range(len(cameras))]
    # Long UTF-8 names and nested references stress the combined frame. Extra PTZ
    # actions can exceed the storage budget without reaching the layer count limit.
    for doc in (app, room):
        base = doc["scenes"][0]
        layer = base["layers"][0]
        base["layers"] = [
            layer | dict(id=f"{i:032x}", name=str(i), kind="camera", sourceId=str(i))
            for i in range(len(cameras))
        ]
        doc["scenes"] = [base]
        doc["mediaId"] = doc["programId"] = base["id"]
        for i in range(190):
            layers = [
                layer
                | dict(
                    id=f"{128 + 10 * i + j:032x}", name=str(j) + "🎥" * 119, kind="scene", sourceId=base["id"]
                )
                for j in range(10)
            ]
            doc["scenes"].append(
                dict(id=f"{i + 3000:032x}", name=str(i), layers=layers, transition=None, entryActions=actions)
            )
        encode_collection(doc, cameras, room=doc is room)
        extra = [doc["scenes"][-1] | dict(id=f"{i + 4000:032x}", layers=[]) for i in range(50)]
        with pytest.raises(ValueError, match="^limit$"):
            encode_collection(doc | {"scenes": doc["scenes"] + extra}, cameras, room=doc is room)
    combined = combined_document(catalog | app, room | {"cameras": cameras})
    assert combined["cameras"] == cameras
    encode({"type": "scenes", "document": combined})
