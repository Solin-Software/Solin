"""Portable visual settings. The caller owns the SQLite snapshot, transaction and image package."""

import json
import math
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass

from ..bible.projection import storage as bible
from ..compositions import repository as compositions
from ..scenes.commands import ROOM_COLLECTION_ID
from ..scenes.operator_store import CARD_MODES, encode_recording
from ..scenes.store import encode_catalog, encode_collection
from ..scenes.validation import require, validate_workspace


@contextmanager
def _document() -> Iterator[None]:
    """Normalize malformed nested records without treating storage failures as incompatible data."""
    try:
        yield
    except (AttributeError, KeyError, TypeError, OverflowError, RecursionError) as error:
        raise ValueError("Invalid visual settings") from error


def _payload(value: object) -> str:
    payload = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    payload.encode()  # Reject unpaired surrogates before SQLite or the package writer sees them.
    return payload


def _local_catalog(catalog: dict) -> str:
    # The portable schema has no credential fields. Only local storage needs empty slots.
    require(isinstance(catalog["cameras"], list))
    cameras = []
    for camera in catalog["cameras"]:
        require(isinstance(camera, dict) and "credentialRef" not in camera)
        control = camera.get("ptz", {})
        require(isinstance(control, dict) and "credentialRef" not in control)
        local = camera | {"credentialRef": ""}
        if control.get("protocol") == "onvif":
            local["ptz"] = control | {"credentialRef": ""}
        cameras.append(local)
    return encode_catalog(catalog | {"cameras": cameras})


def _operator(rows: list) -> None:
    require(isinstance(rows, list) and bool(rows))
    seen = set()
    for row in rows:
        require(isinstance(row, list) and len(row) == 3)
        require(all(isinstance(field, str) and "\0" not in field for field in row))
        kind, key, value = row
        require((kind, key) not in seen)
        seen.add((kind, key))
        if kind == "dock":
            require(not key and value in ("0", "1", "2"))
        elif kind == "card_mode":
            require(not key and value in CARD_MODES)
        elif kind == "pictures":
            require(bool(key) and value.isascii() and value.isalnum())
        else:
            require(kind == "windows" and bool(key))
            # SceneWindows restores only these four finite coordinates.
            rect = json.loads(value)
            require(isinstance(rect, dict) and rect.keys() == {"x", "y", "width", "height"})
            require(all(type(n) in (int, float) and math.isfinite(n) for n in rect.values()))
    _payload(rows)


@dataclass(frozen=True, slots=True)
class _SceneRows:
    catalog: str | None
    collections: dict[str, str]
    operator: list
    recording: str | None


def _scene_rows(value: dict) -> _SceneRows:
    with _document():
        require(bool(value) and value.keys() <= {"catalog", "collections", "operator", "recording"})
        require(("catalog" in value) == ("collections" in value))
        catalog = None
        collections = {}
        if "catalog" in value:
            workspace = value["catalog"]
            catalog = _local_catalog(workspace)
            documents = value["collections"]
            # Older workspaces acquire the optional room collection on first use.
            expected = {item["id"] for item in workspace["collections"]}
            require(isinstance(documents, dict) and documents.keys() - {ROOM_COLLECTION_ID} == expected)
            for key, document in documents.items():
                collections[key] = encode_collection(
                    document, workspace["cameras"], room=key == ROOM_COLLECTION_ID
                )
        if "operator" in value:
            _operator(value["operator"])
        recording = None
        if "recording" in value:
            recording = encode_recording(value["recording"])
            _payload(value["recording"])
        return _SceneRows(catalog, collections, value.get("operator", []), recording)


def read_scenes(db: sqlite3.Connection, key: str) -> dict | None:
    value = {}
    with _document():
        row = db.execute("SELECT catalog FROM scene_workspaces WHERE profile_id=?", (key,)).fetchone()
        if row:
            catalog = json.loads(row[0])
            validate_workspace(catalog)
            for camera in catalog["cameras"]:
                del camera["credentialRef"]
                camera.get("ptz", {}).pop("credentialRef", None)
            value["catalog"] = catalog
        documents = {
            identifier: json.loads(payload)
            for identifier, payload in db.execute(
                "SELECT id, document FROM scene_collections WHERE profile_id=?", (key,)
            )
        }
        if documents:
            value["collections"] = documents
        rows = db.execute(
            "SELECT kind, key, value FROM scene_operator WHERE profile_id=? ORDER BY kind, key", (key,)
        )
        if operator := [list(row) for row in rows]:
            value["operator"] = operator
        row = db.execute("SELECT config FROM scene_recording WHERE profile_id=?", (key,)).fetchone()
        if row:
            value["recording"] = json.loads(row[0])
    return validate_scenes(value) if value else None


def validate_scenes(raw: object) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("Invalid scene settings")
    _scene_rows(raw)
    return raw


def write_scenes(db: sqlite3.Connection, key: str, value: dict) -> None:
    rows = _scene_rows(value)
    if rows.catalog is not None:
        db.execute(
            "INSERT INTO scene_workspaces(profile_id, revision, catalog) VALUES (?, 1, ?)",
            (key, rows.catalog),
        )
        db.executemany(
            "INSERT INTO scene_collections(profile_id, id, document) VALUES (?, ?, ?)",
            ((key, identifier, document) for identifier, document in rows.collections.items()),
        )
    if rows.operator:
        db.executemany(
            "INSERT INTO scene_operator(profile_id, kind, key, value) VALUES (?, ?, ?, ?)",
            ((key, *row) for row in rows.operator),
        )
    if rows.recording is not None:
        db.execute("INSERT INTO scene_recording(profile_id, config) VALUES (?, ?)", (key, rows.recording))


def _compositions(raw: object) -> compositions.Library:
    with _document():
        library = compositions.decode(raw)
        require(not library.last or any(p.id == library.last for p in library.presets))
        return library


def read_compositions(db: sqlite3.Connection, key: str) -> dict | None:
    row = db.execute("SELECT library FROM composition_libraries WHERE profile_id=?", (key,)).fetchone()
    with _document():
        return validate_compositions(json.loads(row[0])) if row else None


def validate_compositions(raw: object) -> dict:
    return json.loads(compositions.encode(_compositions(raw)))


def composition_images(value: dict) -> set[str]:
    return _compositions(value).sources()


def write_compositions(db: sqlite3.Connection, key: str, value: dict) -> None:
    db.execute(
        "INSERT INTO composition_libraries(profile_id, revision, library) VALUES (?, 1, ?)",
        (key, compositions.encode(_compositions(value))),
    )


def _themes(raw: object) -> bible.Themes:
    with _document():
        if not isinstance(raw, dict) or raw.keys() != {"themes"}:
            raise ValueError("Invalid Bible theme library")
        themes = bible.decode(raw["themes"])
        # The storage decoder reads named fields and otherwise ignores future record metadata.
        require(all(item.keys() == {"key", "name", "design"} for item in raw["themes"]))
        return themes


def read_bible_themes(db: sqlite3.Connection, key: str) -> dict | None:
    row = db.execute("SELECT library FROM bible_theme_libraries WHERE profile_id=?", (key,)).fetchone()
    with _document():
        return validate_bible_themes({"themes": json.loads(row[0])}) if row else None


def validate_bible_themes(raw: object) -> dict:
    return {"themes": [asdict(theme) for theme in _themes(raw)]}


def bible_images(value: dict) -> set[str]:
    return {theme.design.image for theme in _themes(value) if theme.design.image}


def bible_keys(value: dict) -> set[str]:
    return {theme.key for theme in _themes(value)}


def write_bible_themes(db: sqlite3.Connection, key: str, value: dict) -> None:
    db.execute(
        "INSERT INTO bible_theme_libraries(profile_id, revision, library) VALUES (?, 1, ?)",
        (key, _payload(validate_bible_themes(value)["themes"])),
    )
