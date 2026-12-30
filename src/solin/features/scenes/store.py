"""Serial scene worker storage. Only publish snapshots and history after commit."""

import json
import sqlite3
import zlib
from collections import deque
from contextlib import closing
from dataclasses import dataclass, field, replace
from pathlib import Path

from .commands import (
    ROOM_COLLECTION_ID,
    SOURCE_NAMES,
    SourceNames,
    delete_preset,
    edit,
    entry,
    find,
    fresh,
    fresh_room,
    save_camera_image,
)
from .composition import camera_bindings
from .validation import camera_references, name, require, validate_collection, validate_workspace

# Independent budgets allow camera changes without reading every collection.
# The 8 MiB frame carries two collections, one catalog and up to 1 MiB of routing and ID prefixes.
_CATALOG_BYTES = 1024 * 1024
_COLLECTION_BYTES = 3 * 1024 * 1024


def _encode(value: dict, budget: int) -> str:
    payload = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"), sort_keys=True)
    require(len(payload.encode()) <= budget, "limit")
    return payload


def encode_catalog(catalog: dict) -> str:
    """Validate and serialize a shared workspace within its control frame budget."""
    validate_workspace(catalog)
    return _encode(catalog, _CATALOG_BYTES)


def encode_collection(document: dict, cameras: list[dict], *, room: bool = False) -> str:
    """Validate against the shared catalog's cameras and enforce the document budget."""
    validate_collection(document if room else _program_defaults(document), cameras, room=room)
    return _encode(document, _COLLECTION_BYTES)


def _default_program_id(document: dict) -> str:
    scenes = document["scenes"]
    require(isinstance(scenes, list) and bool(scenes))
    for scene in scenes:
        if any(layer["kind"] == "camera" for layer in scene["layers"]):
            return scene["id"]
    # A fresh v14 collection has an empty camera placeholder alongside its media scene.
    return next((s["id"] for s in scenes if s["id"] != document["mediaId"]), scenes[0]["id"])


def _program_defaults(document: dict) -> dict:
    """Expose a complete snapshot while missing fields remain eligible for import."""
    require(isinstance(document, dict))
    if "programId" in document and "programEnabled" in document:
        return document
    result = document.copy()
    result.setdefault("programEnabled", False)
    if "programId" not in result:
        result["programId"] = _default_program_id(document)
    return result


def _action_presets(document: dict) -> frozenset[str]:
    return frozenset(
        action["presetId"] for scene in document["scenes"] for action in scene.get("entryActions", [])
    )


def _remove_preset_actions(document: dict, preset: str) -> bool:
    changed = False
    for scene in document["scenes"]:
        if actions := scene.get("entryActions"):
            kept = [action for action in actions if action["presetId"] != preset]
            if len(kept) != len(actions):
                scene["entryActions"] = kept
                changed = True
    return changed


@dataclass(frozen=True, slots=True)
class _HistoryEntry:
    document: bytes
    presets: frozenset[str]

    @classmethod
    def pack(cls, payload: str, presets: frozenset[str]) -> "_HistoryEntry":
        return cls(zlib.compress(payload.encode(), level=1), presets)

    def unpack(self) -> dict:
        return json.loads(zlib.decompress(self.document))


def _authoring_state(document: dict) -> dict:
    # Live output choices and the optional spelling of an empty action list are not edits.
    return document | {
        "automatic": False,
        "baseId": "",
        "programId": "",
        "programEnabled": False,
        "scenes": [scene | {"entryActions": scene.get("entryActions", [])} for scene in document["scenes"]],
    }


def _clean_history(
    stack: deque[_HistoryEntry],
    active: dict,
    cameras: list[dict],
    preset: str,
    active_changed: bool,
    *,
    room: bool,
) -> deque[_HistoryEntry]:
    """Preserve unrelated edits on both sides of a removed action, skipping empty steps."""
    kept: deque[_HistoryEntry] = deque(maxlen=stack.maxlen)
    # Only an affected snapshot and its immediate neighbors can collapse into one.
    previous = _authoring_state(active) if active_changed else None
    for item in reversed(stack):
        affected = preset in item.presets
        if not affected and previous is None:
            kept.appendleft(item)
            continue
        if previous is None:
            previous = _authoring_state(kept[0].unpack() if kept else active)
        document = item.unpack()
        if affected:
            _remove_preset_actions(document, preset)
        state = _authoring_state(document)
        if state != previous:
            if affected:
                payload = encode_collection(document, cameras, room=room)
                item = _HistoryEntry.pack(payload, item.presets - {preset})
            kept.appendleft(item)
        previous = state if affected else None
    return kept


@dataclass(slots=True)
class _History:
    undo: deque[_HistoryEntry] = field(default_factory=lambda: deque(maxlen=100))
    redo: deque[_HistoryEntry] = field(default_factory=lambda: deque(maxlen=100))

    def cleaned(
        self, active: dict, cameras: list[dict], preset: str, changed: bool, *, room: bool
    ) -> "_History":
        return _History(
            _clean_history(self.undo, active, cameras, preset, changed, room=room),
            _clean_history(self.redo, active, cameras, preset, changed, room=room),
        )

    def restore(self, action: str, current: dict) -> dict:
        history = self.undo if action == "undo" else self.redo
        require(bool(history), "history_empty")
        restored = _program_defaults(history[-1].unpack())
        # Only fall back to the snapshot's route when its current target disappears.
        ids = {scene["id"] for scene in restored["scenes"]}
        for route in ("baseId", "programId"):
            if current[route] in ids:
                restored[route] = current[route]
        restored["programEnabled"] = current["programEnabled"]
        if "automatic" in current:
            restored["automatic"] = current["automatic"]
        return restored

    def record(self, action: str, previous: _HistoryEntry) -> None:
        if action == "undo":
            self.undo.pop()
            self.redo.append(previous)
        else:
            self.undo.append(previous)
            if action == "redo":
                self.redo.pop()
            else:
                self.redo.clear()


@dataclass(frozen=True, slots=True)
class _Collection:
    """Retain validated JSON, never a mutable reference shared with the caller."""

    payload: str
    presets: frozenset[str]

    @classmethod
    def prepare(cls, document: dict, cameras: list[dict], *, room: bool = False) -> "_Collection":
        return cls(encode_collection(document, cameras, room=room), _action_presets(document))

    def unpack(self) -> dict:
        return json.loads(self.payload)

    def without_preset(self, preset: str, cameras: list[dict], *, room: bool = False) -> "_Collection":
        if preset not in self.presets:
            return self
        document = self.unpack()
        _remove_preset_actions(document, preset)
        return _Collection.prepare(document, cameras, room=room)


@dataclass(frozen=True, slots=True)
class _Snapshot:
    revision: int
    collection_id: str
    catalog: str
    app: _Collection
    room: _Collection


def credential_references(db: sqlite3.Connection, profile: str) -> tuple[str, ...]:
    """Collect opaque vault references inside the profile deletion transaction."""
    row = db.execute("SELECT catalog FROM scene_workspaces WHERE profile_id=?", (profile,)).fetchone()
    if not row:
        return ()
    try:
        cameras = json.loads(row[0])["cameras"]
        return tuple(camera_references(cameras))
    except (KeyError, ValueError, TypeError, RecursionError):
        # A damaged workspace must not prevent explicit profile deletion.
        return ()


class SceneStore:
    """One serial worker per Solin profile, using the initialized profile database."""

    def __init__(
        self,
        path: Path,
        profile_id: str,
        names: tuple[str, str, str],
        *,
        room_names: tuple[str, str, str] = ("Participants", "Media", "Media with participants"),
        source_names: SourceNames = SOURCE_NAMES,
    ) -> None:
        self._path = path
        self._profile = profile_id
        self._names = names
        self._room_names = room_names
        self._source_names = source_names
        self._current: _Snapshot | None = None
        self._app_history = _History()
        self._room_history = _History()
        self.app_document: dict = {}
        self.room_document: dict = {}

    def _publish(self, snapshot: _Snapshot) -> None:
        # Both editors receive the same committed camera catalog. Future commands
        # rebuild candidates from the private JSON, never from these public dicts.
        catalog = json.loads(snapshot.catalog)
        self.app_document = (
            catalog | _program_defaults(snapshot.app.unpack()) | {"revision": snapshot.revision}
        )
        self.room_document = snapshot.room.unpack() | {
            "revision": snapshot.revision,
            "collectionId": ROOM_COLLECTION_ID,
            "collections": [{"id": ROOM_COLLECTION_ID, "name": self._names[0]}],
            "cameras": catalog["cameras"],
        }
        self._current = snapshot

    @property
    def can_undo(self) -> bool:
        return bool(self._app_history.undo)

    @property
    def can_redo(self) -> bool:
        return bool(self._app_history.redo)

    @property
    def room_can_undo(self) -> bool:
        return bool(self._room_history.undo)

    @property
    def room_can_redo(self) -> bool:
        return bool(self._room_history.redo)

    def _read(self, db: sqlite3.Connection, key: str, revision: int) -> dict:
        require(isinstance(key, str), "corrupt")
        row = db.execute(
            "SELECT w.revision, c.document FROM scene_workspaces w "
            "LEFT JOIN scene_collections c ON c.profile_id=w.profile_id AND c.id=? "
            "WHERE w.profile_id=?",
            (key, self._profile),
        ).fetchone()
        require(row is not None, "not_found")
        require(row[0] == revision, "conflict")
        try:
            return json.loads(row[1])
        except (TypeError, ValueError, RecursionError):
            raise ValueError("corrupt") from None

    def _insert(self, db: sqlite3.Connection, key: str, document: str) -> None:
        db.execute(
            "INSERT INTO scene_collections(profile_id,id,document) VALUES(?,?,?)",
            (self._profile, key, document),
        )

    def load(self) -> dict:
        with closing(sqlite3.connect(self._path)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT w.revision, w.catalog, r.document FROM scene_workspaces w "
                "LEFT JOIN scene_collections r ON r.profile_id=w.profile_id AND r.id=? "
                "WHERE w.profile_id=?",
                (ROOM_COLLECTION_ID, self._profile),
            ).fetchone()
            if row is None:
                if not db.execute("SELECT 1 FROM profiles WHERE id=?", (self._profile,)).fetchone():
                    raise ValueError("not_found")
                initial = entry(name(self._names[0], 80))
                catalog = {
                    "collections": [initial],
                    "collectionId": initial["id"],
                    "automatic": True,
                    "cameras": [],
                }
                document = fresh(self._names, catalog["cameras"], self._source_names)
                revision = 1
            else:
                revision = row[0]
                try:
                    catalog = json.loads(row[1])
                    document = self._read(db, catalog["collectionId"], revision)
                    if row[2] is not None:
                        # A consistent read needs no write lock during validation.
                        db.commit()
                except (ValueError, TypeError, KeyError, RecursionError):
                    raise ValueError("corrupt") from None
            room_payload = row[2] if row is not None else None
            try:
                encoded = encode_catalog(catalog)
                cameras = catalog["cameras"]
                app = _Collection.prepare(document, cameras)
                room_document = (
                    fresh_room(self._room_names, self._source_names)
                    if room_payload is None
                    else json.loads(room_payload)
                )
                room = _Collection.prepare(room_document, cameras, room=True)
                snapshot = _Snapshot(revision, catalog["collectionId"], encoded, app, room)
            except (ValueError, TypeError, KeyError, RecursionError):
                raise ValueError("corrupt") from None
            if row is None:
                db.execute(
                    "INSERT INTO scene_workspaces(profile_id,revision,catalog) VALUES(?,?,?)",
                    (self._profile, revision, encoded),
                )
                self._insert(db, snapshot.collection_id, app.payload)
            if room_payload is None:
                self._insert(db, ROOM_COLLECTION_ID, room.payload)

        previous = self._current
        if previous is not None and previous != snapshot:
            changed = camera_bindings(json.loads(previous.catalog)["cameras"]) != camera_bindings(cameras)
            if changed or previous.collection_id != snapshot.collection_id or previous.app != app:
                self._app_history = _History()
            if changed or previous.room != room:
                self._room_history = _History()
        self._publish(snapshot)
        return self.app_document

    def _inactive_updates(
        self, db: sqlite3.Connection, current: _Snapshot, catalog: dict, preset: str
    ) -> dict[str, str]:
        updates = {}
        original_cameras = json.loads(current.catalog)["cameras"]
        for collection in catalog["collections"]:
            key = collection["id"]
            if key == current.collection_id:
                continue
            document = self._read(db, key, current.revision)
            try:
                # Reject corrupt input even if removing the action would hide the damage.
                validate_collection(_program_defaults(document), original_cameras)
                if _remove_preset_actions(document, preset):
                    updates[key] = encode_collection(document, catalog["cameras"])
            except (ValueError, TypeError, KeyError, RecursionError):
                raise ValueError("corrupt") from None
        return updates

    def _prepare(
        self,
        db: sqlite3.Connection,
        current: _Snapshot,
        catalog: dict,
        action: str,
        args: dict,
        *,
        room: bool,
    ) -> _Snapshot:
        app, online = current.app, current.room
        cameras = catalog["cameras"]
        if action in ("activateCollection", "deleteCollection"):
            active = catalog["collectionId"]
            entries = catalog["collections"]
            if action == "deleteCollection":
                require(bool(args["id"]) and active != args["id"], "replacement_required")
                entries.remove(find(entries, active))
            catalog["collectionId"] = find(entries, args["id"])["id"]
            document = self._read(db, catalog["collectionId"], current.revision)
            try:
                app = _Collection.prepare(document, cameras)
            except (ValueError, TypeError, KeyError, RecursionError):
                raise ValueError("corrupt") from None
        elif action == "saveCameraImage":
            save_camera_image(cameras, args)
        elif action == "deletePreset":
            delete_preset(cameras, args)
            app = app.without_preset(args["presetId"], cameras)
            online = online.without_preset(args["presetId"], cameras, room=True)
        else:
            stored = (online if room else app).unpack()
            document = _program_defaults(stored)
            if action in ("undo", "redo"):
                history = self._room_history if room else self._app_history
                document = history.restore(action, document)
            else:
                edit(catalog, document, action, args, room=room)
            # Preserve explicit choices even when they equal the v14 defaults. Unrelated
            # edits leave missing fields available to the revision-seven supplement.
            if "programEnabled" not in stored and action != "setProgramEnabled":
                del document["programEnabled"]
            if "programId" not in stored:
                selected = action == "setRoutes" or (action == "setAutomatic" and "programId" in args)
                if not selected and document["programId"] == _default_program_id(document):
                    del document["programId"]
            if room:
                online = _Collection.prepare(document, cameras, room=True)
            else:
                app = _Collection.prepare(document, cameras)
        return _Snapshot(current.revision + 1, catalog["collectionId"], encode_catalog(catalog), app, online)

    def execute(self, action: str, args: dict, *, room: bool = False) -> dict:
        require(isinstance(action, str) and isinstance(args, dict) and isinstance(room, bool))
        if room:
            require(action not in ("createCollection", "activateCollection", "deleteCollection"))
        if self._current is None:
            self.load()
        current = self._current
        assert current is not None
        catalog = json.loads(current.catalog)
        cameras = catalog["cameras"]
        with closing(sqlite3.connect(self._path)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            insertion = None
            try:
                if action == "createCollection":
                    collection = entry(name(args["name"], 80))
                    catalog["collections"].append(collection)
                    candidate = replace(
                        current, revision=current.revision + 1, catalog=encode_catalog(catalog)
                    )
                    insertion = (
                        collection["id"],
                        encode_collection(fresh(self._names, cameras, self._source_names), cameras),
                    )
                else:
                    candidate = self._prepare(db, current, catalog, action, args, room=room)
            except (KeyError, TypeError):
                raise ValueError("invalid") from None
            old_id = current.collection_id
            switched = candidate.collection_id != old_id
            updates = {}
            previous = None
            cleaned = None
            if not switched and candidate.app != current.app:
                updates[old_id] = candidate.app.payload
            if candidate.room != current.room:
                updates[ROOM_COLLECTION_ID] = candidate.room.payload
            if action == "deletePreset":
                preset = args["presetId"]
                updates.update(self._inactive_updates(db, current, catalog, preset))
                cleaned = (
                    self._app_history.cleaned(
                        candidate.app.unpack(), cameras, preset, old_id in updates, room=False
                    ),
                    self._room_history.cleaned(
                        candidate.room.unpack(), cameras, preset, ROOM_COLLECTION_ID in updates, room=True
                    ),
                )
            elif updates and action not in ("setRoutes", "setProgramEnabled", "setAutomatic"):
                before = current.room if room else current.app
                previous = _HistoryEntry.pack(before.payload, before.presets)

            # Keep validation and serialization outside the shared database write lock.
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT revision FROM scene_workspaces WHERE profile_id=?", (self._profile,)
            ).fetchone()
            require(row is not None, "not_found")
            require(row[0] == current.revision, "conflict")
            if not updates and candidate.catalog == current.catalog:
                db.commit()
                self._publish(current)
                return self.room_document if room else self.app_document
            if insertion is not None:
                self._insert(db, *insertion)
            elif action == "deleteCollection":
                db.execute(
                    "DELETE FROM scene_collections WHERE profile_id=? AND id=?", (self._profile, old_id)
                )
            elif updates:
                cursor = db.executemany(
                    "UPDATE scene_collections SET document=? WHERE profile_id=? AND id=?",
                    ((payload, self._profile, identifier) for identifier, payload in updates.items()),
                )
                require(cursor.rowcount == len(updates), "corrupt")
            if action == "deletePreset":
                db.execute(
                    "DELETE FROM scene_operator WHERE profile_id=? AND kind='pictures' AND key=?",
                    (self._profile, args["presetId"]),
                )
            cursor = db.execute(
                "UPDATE scene_workspaces SET revision=?,catalog=? WHERE profile_id=?",
                (candidate.revision, candidate.catalog, self._profile),
            )
            require(cursor.rowcount == 1, "conflict")

        if switched:
            self._app_history = _History()
        elif cleaned is not None:
            self._app_history, self._room_history = cleaned
        elif previous is not None:
            history = self._room_history if room else self._app_history
            history.record(action, previous)
        self._publish(candidate)
        return self.room_document if room else self.app_document
