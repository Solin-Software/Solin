"""Read scene files for profiles eligible for import."""

import json
import ntpath
import re
import sqlite3
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid5

from .legacy_cameras import CameraImport, unique_object
from .operator_store import DEFAULT_RECORDING_RESOLUTION, encode_recording
from .store import encode_catalog, encode_collection
from .validation import require, validate_workspace

_DEFAULT = "solin.scene-profile.default"
_NAMESPACE = UUID("fb4ab0a2-305c-4dd6-a78e-3ba2e4d19d66")
_CONTENT_SCENE = str(uuid5(_NAMESPACE, "default-scene:content"))
_CAMERA_SCENE = str(uuid5(_NAMESPACE, "default-scene:camera"))
_DOCUMENT_LIMIT = 8 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class SceneSource:
    """One catalog snapshot for both the workspace and the profile-wide recording choice."""

    root: Path
    active: str
    collections: list[dict]
    recording: str | None


@dataclass(frozen=True, slots=True)
class ImportedWorkspace:
    catalog: str
    documents: dict[str, str]

    def apply(self, db: sqlite3.Connection, profile: str) -> None:
        db.execute(
            "INSERT INTO scene_workspaces(profile_id, revision, catalog) VALUES (?, 1, ?)",
            (profile, self.catalog),
        )
        db.executemany(
            "INSERT INTO scene_collections(profile_id, id, document) VALUES (?, ?, ?)",
            ((profile, key, payload) for key, payload in self.documents.items()),
        )


@dataclass(frozen=True, slots=True)
class ProgramSupplement:
    """Only changed local collections, validated before acquiring the import write lock."""

    documents: dict[str, str]

    def apply(self, db: sqlite3.Connection, profile: str) -> None:
        updated = db.executemany(
            "UPDATE scene_collections SET document=? WHERE profile_id=? AND id=?",
            ((payload, profile, key) for key, payload in self.documents.items()),
        )
        require(updated.rowcount == len(self.documents), "conflict")
        db.execute("UPDATE scene_workspaces SET revision=revision+1 WHERE profile_id=?", (profile,))


def _read(path: Path, limit: int, versions: range) -> dict | None:
    require(not path.is_symlink() and not path.is_junction())
    try:
        with path.open("rb") as stream:
            raw = stream.read(limit + 1)
    except FileNotFoundError:
        return None
    require(len(raw) <= limit)
    record = json.loads(raw.decode(), object_pairs_hook=unique_object)
    require(isinstance(record, dict))
    version = record["schema_version"]
    require(type(version) is int and version in versions)
    revision = record.get("revision", 0)
    require(type(revision) is int and revision >= 0)
    return record


def _items(record: dict, key: str, maximum: int, *, optional: bool = False) -> list[dict]:
    items = record.get(key, []) if optional else record[key]
    require(isinstance(items, list) and len(items) <= maximum and all(isinstance(x, dict) for x in items))
    return items


def read_scene_source(root: Path) -> SceneSource:
    require(all(not path.is_symlink() and not path.is_junction() for path in (root.parent, root)))
    try:
        record = _read(root / "scene_profiles.json", 128 * 1024, range(1, 4))
        return _catalog(root, record)
    except (ValueError, TypeError, KeyError, RecursionError, OverflowError):
        raise ValueError("Invalid or unsupported legacy scene catalog") from None


def _catalog(root: Path, record: dict | None) -> SceneSource:
    if record is None:
        return SceneSource(root, "", [], None)

    version = record["schema_version"]
    active = record["active_collection_id"]
    recording = None
    entries = []
    ids = set()
    for item in _items(record, "collections", 64):
        key = item["id"]
        require(bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", key)))
        require(not ntpath.isreserved(key) and key not in ids)
        ids.add(key)
        entries.append({"id": key, "name": item["name"]})
        if version == 1:
            require("recording" not in item)
            continue
        config = item["recording"]
        if version == 2:
            require(isinstance(config, dict) and "resolution" not in config)
            config = config | {"resolution": DEFAULT_RECORDING_RESOLUTION}
        encoded = encode_recording(config)
        if key == active:
            recording = encoded
    # An interrupted activation never replaces the last committed collection.
    require(active in ids)
    require(record.get("pending_collection_id", "") in ("", *ids))
    return SceneSource(root, active, entries, recording)


def _collections(source: SceneSource) -> tuple[dict, dict[str, Path]]:
    root = source.root
    folder = root / "scene_profiles"
    require(not folder.is_symlink() and not folder.is_junction())
    if source.active:
        paths = {entry["id"]: folder / (entry["id"] + ".json") for entry in source.collections}
        return {"collectionId": source.active, "collections": source.collections}, paths
    path = folder / f"{_DEFAULT}.json"
    if not path.is_file():
        path = root / "scenes.json"
    if not path.is_file():
        require(not (root / "scene_resources.json").exists() and not folder.exists())
        return {}, {}
    return {"collectionId": _DEFAULT, "collections": [{"id": _DEFAULT, "name": "Profile 1"}]}, {
        _DEFAULT: path
    }


def _runtime(root: Path) -> dict[str, dict]:
    raw = _read(root / "scenes_runtime.json", 512 * 1024, range(1, 5))
    if raw is None:
        return {}
    states = _items(raw, "states", 512) if raw["schema_version"] == 4 else [raw]
    result = {}
    for state in states:
        key = state["document_id"]
        require(isinstance(key, str) and bool(key) and key not in result)
        require(type(state["schema_version"]) is int and 1 <= state["schema_version"] <= 4)
        outputs = _outputs(state)
        require(outputs.keys() == {"media_windows", "virtual_camera"})
        for output in outputs.values():
            mode = output.get("mode", "auto")
            require(mode in ("manual", "auto"))
            if state["schema_version"] == 4:
                selected = output["base_scene_id"]
                require(bool(selected))
            else:
                selected = output.get("manual_scene_id", "")
                require(mode != "manual" or bool(selected))
            require(isinstance(selected, str) and len(selected) <= 128)
        require(isinstance(outputs["virtual_camera"].get("enabled", False), bool))
        result[key] = outputs
    return result


def _outputs(record: dict) -> dict[str, dict]:
    outputs = _items(record, "outputs", 2, optional=True)
    by_bus = {output["bus_id"]: output for output in outputs}
    require(len(by_bus) == len(outputs) and by_bus.keys() <= {"media_windows", "virtual_camera"})
    return by_bus


def _routes(raw: dict, state: dict, scenes: list[dict]) -> dict:
    outputs = _outputs(raw)
    ids = {scene["id"] for scene in scenes}
    first = scenes[0]["id"]

    def selection(bus: str, initial: str) -> str:
        if raw["schema_version"] < 12:
            initial = outputs.get(bus, {}).get("default_scene_id") or initial
        saved = state.get(bus, {})
        manual = saved.get("manual_scene_id")
        if manual in ids:
            initial = manual
        selected = saved.get("base_scene_id", initial)
        return selected if selected in ids else first

    startup = outputs.get("virtual_camera", {}).get("start_with_solin", False)
    require(isinstance(startup, bool))
    return {
        "baseId": selection("media_windows", _CONTENT_SCENE),
        "programId": selection("virtual_camera", _CAMERA_SCENE),
        "programEnabled": state["virtual_camera"].get("enabled", False) if state else startup,
    }


def _media_id(document: dict) -> str:
    assignments = set()
    buses = set()
    for mapping in _items(document, "automation", 2):
        bus = mapping["bus_id"]
        require(bus in ("media_windows", "virtual_camera") and bus not in buses)
        buses.add(bus)
        targets = mapping["assignments"]
        require(isinstance(targets, dict))
        assignments.update(targets.values() if targets else [""])
    require(len(assignments) <= 1)
    return next(iter(assignments), "")


def _transition(spec: dict) -> dict:
    return {"kind": spec["kind"], "duration": spec["duration_ms"]}


def _sources(document: dict, resources: CameraImport, shared: bool) -> dict[str, tuple[str, str, bool]]:
    sources = {}
    for source in _items(document, "sources", 256):
        key, kind = source["id"], source["type"]
        require(key not in sources)
        enabled = source.get("enabled", True)
        require(isinstance(enabled, bool))
        if kind in ("solin_content", "idle_screen", "yeartext"):
            if document["schema_version"] >= 12:
                require(
                    kind == "solin_content"
                    and source["configuration"].get("mode", "presentation") == "presentation"
                )
            target = ("content", "content")
        elif kind == "scene_reference":
            target = ("scene", source["configuration"]["target_scene_id"])
        elif kind in ("camera_ref", "local_camera", "rtsp_camera"):
            if kind == "camera_ref":
                require(shared and set(source) == {"id", "type", "enabled"})
            elif key not in resources.cameras:
                require(not shared)
                resources.add(source)
            camera_id = key
            if key == "solin.camera.default" and key not in resources.cameras and resources.cameras:
                camera_id = next(iter(resources.cameras))
            require(camera_id in resources.cameras)
            enabled = enabled and camera_id not in resources.disabled
            target = ("camera", camera_id)
        else:
            require(kind in ("color", "image", "remote_participant"))
            target = (kind, key)
        sources[key] = (*target, enabled)
    return sources


def _layer(raw: dict, source: tuple[str, str, bool]) -> dict:
    kind, key, enabled = source
    # Never silently drop a layer or expose a hidden source on projection.
    require(kind in ("scene", "content", "camera"))
    require(raw.get("opacity", 1) == 1 and raw.get("border_width", 0) == raw.get("corner_radius", 0) == 0)
    rect, crop = raw.get("rect", {}), raw.get("crop", {})
    visible = raw.get("visible", True)
    require(isinstance(visible, bool))
    rotation = raw.get("rotation_degrees", 0)
    mirror = raw.get("mirror_x", False)
    vertical = raw.get("mirror_y", False)
    require(isinstance(mirror, bool) and isinstance(vertical, bool))
    require(type(rotation) in (int, float) and -360 <= rotation <= 360)
    if vertical:
        # Vertical reflection equals horizontal reflection followed by a half turn.
        mirror = not mirror
        rotation = (rotation + 180) % 360
    return {
        "id": raw["id"],
        "name": raw["name"],
        "kind": kind,
        "sourceId": key,
        "x": rect.get("x", 0),
        "y": rect.get("y", 0),
        "width": rect.get("width", 1),
        "height": rect.get("height", 1),
        "crop": {side: crop.get(side, 0) for side in ("left", "top", "right", "bottom")},
        "rotation": rotation,
        "fit": raw.get("fit_mode", "contain"),
        "locked": raw.get("locked", False),
        "mirror": mirror,
        "visible": visible and enabled,
    }


def _document(raw: dict, state: dict, resources: CameraImport, shared: bool) -> dict:
    sources = _sources(raw, resources, shared)
    if not shared:
        local_ids = set()
        for preset in _items(raw, "camera_presets", 512, optional=True):
            key = preset["id"]
            require(key not in local_ids)
            local_ids.add(key)
            if key in resources.presets:
                require(resources.presets[key] == preset["camera_source_id"])
            else:
                resources.add_preset(preset)
    cameras = {key for kind, key, _ in sources.values() if kind == "camera"}
    policy = raw["transition_policy"]
    overrides = policy.get("overrides", {})
    scenes = []
    for scene in _items(raw, "scenes", 256):
        key = scene["id"]
        actions = []
        for action in _items(scene, "entry_actions", 128, optional=True):
            require(action["type"] == "recall_ptz_preset")
            preset = action["preset_id"]
            require(resources.presets[preset] in cameras)
            actions.append(
                {
                    "presetId": preset,
                    "timeoutMs": action.get("timeout_ms", 4000),
                    "onTimeout": action.get("on_timeout", "keep_current"),
                }
            )
        scenes.append(
            {
                "id": key,
                "name": scene["name"],
                "transition": _transition(overrides[key]) if key in overrides else None,
                "layers": [
                    _layer(layer, sources[layer["source_id"]]) for layer in _items(scene, "layers", 128)
                ],
                "entryActions": actions,
                **({"part": scene["part"]} if "part" in scene else {}),
            }
        )
    ids = {scene["id"] for scene in scenes}
    require(bool(ids) and overrides.keys() <= ids)
    require(all(key in ids for kind, key, _ in sources.values() if kind == "scene"))
    return {
        **_routes(raw, state, scenes),
        "mediaId": _media_id(raw),
        "transition": _transition(policy["default"]),
        "scenes": scenes,
    }


def _workspace(
    source: SceneSource, resources: CameraImport, matching: set[str] | None = None
) -> ImportedWorkspace | None:
    try:
        return _read_workspace(source, resources, matching)
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError, OverflowError):
        raise ValueError("Invalid or unsupported legacy scene workspace") from None


def _read_workspace(
    source: SceneSource, resources: CameraImport, matching: set[str] | None
) -> ImportedWorkspace | None:
    root = source.root
    catalog, paths = _collections(source)
    if matching is not None:
        paths = {key: path for key, path in paths.items() if key in matching}
    if not paths:
        return None
    shared = _read(root / "scene_resources.json", 2 * 1024 * 1024, range(1, 4))
    if shared is not None:
        for camera in _items(shared, "cameras", 128):
            resources.add(camera)
        for preset in _items(shared, "camera_presets", 512, optional=True):
            resources.add_preset(preset)

    states = _runtime(root)
    documents = {}
    identities = set()
    active = catalog["collectionId"]
    # The active collection owns the authoritative inline cameras before shared resources.
    for key in sorted(paths, key=lambda k: k != active):
        raw = _read(paths[key], _DOCUMENT_LIMIT, range(9, 15))
        if raw is None:
            raise ValueError("Missing scene collection")
        identity = raw["document_id"]
        require(isinstance(identity, str) and bool(identity) and identity not in identities)
        identities.add(identity)
        state = states.get(identity, {})
        if key == active:
            catalog["automatic"] = state.get("media_windows", {}).get("mode", "auto") == "auto"
        document = _document(raw, state, resources, shared is not None)
        documents[key] = encode_collection(document, list(resources.cameras.values()))
    catalog.setdefault("automatic", True)
    catalog["cameras"] = list(resources.cameras.values())
    return ImportedWorkspace(encode_catalog(catalog), documents)


def prepare_supplement(db: sqlite3.Connection, source: SceneSource, profile: str) -> ProgramSupplement | None:
    """Fill missing revision-six fields, without staging credentials or replacing local scenes."""
    row = db.execute("SELECT catalog FROM scene_workspaces WHERE profile_id=?", (profile,)).fetchone()
    require(row is not None, "conflict")
    catalog = json.loads(row[0])
    validate_workspace(catalog)
    matching = {entry["id"] for entry in catalog["collections"]}
    workspace = _workspace(source, CameraImport(), matching)
    if workspace is None:
        return None

    updates = {}
    for key, payload in workspace.documents.items():
        row = db.execute(
            "SELECT document FROM scene_collections WHERE profile_id=? AND id=?", (profile, key)
        ).fetchone()
        require(row is not None, "conflict")
        local = json.loads(row[0])
        imported = json.loads(payload)
        scenes = {s["id"]: s for s in local["scenes"]}
        program = imported["programId"]
        # Never activate a different local scene when the original target was retired or changed.
        if program in scenes and local.get("programId", program) == program:
            local["programId"] = program
            local.setdefault("programEnabled", imported["programEnabled"])
        for scene in imported["scenes"]:
            if scene["id"] in scenes and "part" in scene:
                scenes[scene["id"]].setdefault("part", scene["part"])
        encoded = encode_collection(local, catalog["cameras"])
        if encoded != row[0]:
            updates[key] = encoded
    return ProgramSupplement(updates) if updates else None


def prepare_workspace(source: SceneSource, destination: str, rollback: ExitStack) -> ImportedWorkspace | None:
    """Validate the entire workspace before staging any protected writes."""
    resources = CameraImport()
    workspace = _workspace(source, resources)
    resources.copy_credentials(source.root.name, destination, rollback)
    return workspace
