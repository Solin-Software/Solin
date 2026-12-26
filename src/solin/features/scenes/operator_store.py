"""Profile-local operator preferences and cached picture references for the scene worker."""

import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from solin.core.media.recording import VIDEO_PROFILES, explicit_device

from .validation import require

DEFAULT_CARD_MODE = "direct"
CARD_MODES = ("both", DEFAULT_CARD_MODE, "controls")
DEFAULT_RECORDING_RESOLUTION = 720
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def default_recording() -> dict:
    audio = {"mode": "system_default", "device_id": "", "display_name": ""}
    return {
        "microphone": audio,
        "system_audio": audio.copy(),
        "output_directory": "",
        "resolution": DEFAULT_RECORDING_RESOLUTION,
    }


def _recording_text(value: object, maximum: int) -> str:
    # Preserve opaque device IDs using the catalog's C0 and DEL exclusions.
    if not isinstance(value, str) or len(value) > maximum or _CONTROL.search(value):
        raise ValueError("invalid")
    return value


def _audio(selection: dict) -> dict:
    require(isinstance(selection, dict) and selection.keys() == {"mode", "device_id", "display_name"})
    mode = selection["mode"]
    require(mode in ("system_default", "none", "device"))
    device_id = _recording_text(selection["device_id"], 1024)
    display_name = _recording_text(selection["display_name"], 512)
    require(bool(device_id) == bool(display_name) == (mode == "device"))
    require(mode != "device" or explicit_device(device_id))
    return {"mode": mode, "device_id": device_id, "display_name": display_name}


def _recording(config: dict) -> dict:
    require(
        isinstance(config, dict)
        and config.keys() == {"microphone", "system_audio", "output_directory", "resolution"}
    )
    resolution = config["resolution"]
    require(type(resolution) is int and resolution in VIDEO_PROFILES)
    directory = _recording_text(config["output_directory"], 4096)
    require(not directory or Path(directory).is_absolute())
    return {
        "microphone": _audio(config["microphone"]),
        "system_audio": _audio(config["system_audio"]),
        "output_directory": directory,
        "resolution": resolution,
    }


def encode_recording(config: dict) -> str:
    return json.dumps(_recording(config), separators=(",", ":"))


class OperatorStore:
    """Keep operator writes independent of collection revisions and authoring history."""

    def __init__(self, path: Path, profile: str) -> None:
        self._path = path
        self._profile = profile

    def enabled(self) -> bool:
        """Probe the active collection without seeding a workspace or loading the camera catalog."""
        with closing(sqlite3.connect(self._path)) as db:
            row = db.execute(
                "SELECT json_type(c.document, '$.programEnabled') "
                "FROM scene_workspaces w JOIN scene_collections c "
                "ON c.profile_id=w.profile_id AND c.id=json_extract(w.catalog, '$.collectionId') "
                "WHERE w.profile_id=?",
                (self._profile,),
            ).fetchone()
        return row is not None and row[0] == "true"

    def load(self) -> dict:
        preferences = {"dock": 0, "cardMode": DEFAULT_CARD_MODE, "windows": {}, "pictures": {}}
        with closing(sqlite3.connect(self._path)) as db:
            for kind, key, value in db.execute(
                "SELECT kind, key, value FROM scene_operator WHERE profile_id=?", (self._profile,)
            ):
                if kind == "dock":
                    preferences["dock"] = int(value)
                elif kind == "card_mode":
                    if not key and value in CARD_MODES:
                        preferences["cardMode"] = value
                else:
                    preferences[kind][key] = value
        return preferences

    def recording(self) -> dict:
        """Return a detached snapshot without opening a scene collection or probing devices."""
        with closing(sqlite3.connect(self._path)) as db:
            row = db.execute(
                "SELECT config FROM scene_recording WHERE profile_id=?", (self._profile,)
            ).fetchone()
        return default_recording() if row is None else _recording(json.loads(row[0]))

    def set_recording(self, config: dict) -> None:
        payload = encode_recording(config)
        with closing(sqlite3.connect(self._path)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute(
                "INSERT INTO scene_recording(profile_id, config) VALUES (?, ?) "
                "ON CONFLICT(profile_id) DO UPDATE SET config=excluded.config",
                (self._profile, payload),
            )

    def set_dock(self, dock: int) -> None:
        require(type(dock) is int and 0 <= dock <= 2)
        self._write("dock", "", str(dock))

    def set_card_mode(self, mode: str) -> None:
        require(mode in CARD_MODES)
        self._write("card_mode", "", mode)

    def set_window(self, key: str, geometry: str) -> None:
        self._write("windows", key, geometry)

    def set_picture(self, key: str, token: str) -> None:
        """Use the profile-unique preset ID as key for transactional deletion with its preset."""
        self._write("pictures", key, token)

    def _write(self, kind: str, key: str, value: str) -> None:
        require(isinstance(key, str) and isinstance(value, str))
        require(not key if kind in ("dock", "card_mode") else bool(key))
        with closing(sqlite3.connect(self._path)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            if kind == "pictures" and not value:
                db.execute(
                    "DELETE FROM scene_operator WHERE profile_id=? AND kind=? AND key=?",
                    (self._profile, kind, key),
                )
            else:
                db.execute(
                    "INSERT INTO scene_operator(profile_id,kind,key,value) VALUES(?,?,?,?) "
                    "ON CONFLICT(profile_id,kind,key) DO UPDATE SET value=excluded.value",
                    (self._profile, kind, key, value),
                )
