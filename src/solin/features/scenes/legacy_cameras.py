"""Translate installed camera connections and copy referenced secrets during profile import."""

import json
import re
from contextlib import ExitStack
from uuid import uuid4

from solin.core.cameras import vault

from .validation import require


def unique_object(items: list[tuple[str, object]]) -> dict:
    record = dict(items)
    require(len(record) == len(items))
    return record


def _credentials(profile: str, reference: str) -> tuple[str, str]:
    """Read the installed vault's version-one envelope without modifying its service."""
    try:
        raw = vault.read_installed_entry(profile, reference)
        if not raw or len(raw.encode()) > 8192:
            raise ValueError
        data = json.loads(raw, object_pairs_hook=unique_object)
        require(isinstance(data, dict) and set(data) == {"schema_version", "username", "password"})
        require(type(data["schema_version"]) is int and data["schema_version"] == 1)
        user, password = data["username"], data["password"]
        require(isinstance(user, str) and 0 < len(user) <= 256 and all(ord(c) >= 32 for c in user))
        require(isinstance(password, str) and 0 < len(password) <= 1024 and "\0" not in password)
        return user, password
    except (ValueError, KeyError, TypeError, RecursionError):
        raise ValueError("Cannot read installed camera credentials") from None


class CameraImport:
    """Keep source references separate from the serialized preview catalog."""

    def __init__(self) -> None:
        self.cameras: dict[str, dict] = {}
        self.presets: dict[str, str] = {}
        self.disabled: set[str] = set()
        self._references: dict[str, str] = {}

    def _reference(self, raw: str) -> str:
        if raw == "":
            return ""
        require(isinstance(raw, str) and bool(re.fullmatch("ptz-[0-9a-f]{32}", raw)))
        # Stream and control can be edited or retired independently.
        reference = uuid4().hex
        self._references[reference] = raw
        return reference

    def copy_credentials(self, source: str, destination: str, rollback: ExitStack) -> None:
        for reference, old in self._references.items():
            user, password = _credentials(source, old)
            rollback.callback(vault.discard, destination, reference)
            if not vault.store(destination, reference, user, password):
                raise ValueError("Cannot save imported camera credentials")

    def _binding(self, binding: dict | None) -> dict:
        if binding is None:
            return {}
        protocol = binding["protocol"]
        if protocol == "onvif":
            return {
                "protocol": protocol,
                "endpoint": binding["endpoint"],
                "profileToken": binding.get("profile_token", ""),
                "credentialRef": self._reference(binding.get("credential_ref", "")),
            }
        if protocol == "visca_ip":
            return {
                "protocol": protocol,
                "host": binding["host"],
                "port": binding.get("port", 52381),
                "transport": binding.get("transport", "udp"),
            }
        require(protocol == "visca_serial")
        return {
            "protocol": protocol,
            "deviceId": binding["device_id"],
            "baudRate": binding.get("baud_rate", 9600),
            "cameraAddress": binding.get("camera_address", 1),
        }

    def add(self, raw: dict) -> None:
        key, kind, config = raw["id"], raw["type"], raw["configuration"]
        require(key not in self.cameras and kind in ("local_camera", "rtsp_camera"))
        enabled = raw.get("enabled", True)
        require(isinstance(enabled, bool))
        if not enabled:
            self.disabled.add(key)
        local = kind == "local_camera"
        self.cameras[key] = {
            "id": key,
            "name": raw["name"],
            "kind": "local" if local else "rtsp",
            "deviceId": config["device_id"] if local else "",
            "uri": "" if local else config["uri"],
            "transport": config.get("transport", "tcp"),
            "latency": config.get("latency_ms", 200),
            "mode": _mode(config) if local else {},
            "credentialRef": self._reference(raw.get("credential_ref", "")),
            "ptz": self._binding(config.get("ptz_binding")),
            "presets": [],
        }

    def add_preset(self, raw: dict) -> None:
        key, owner = raw["id"], raw["camera_source_id"]
        require(key not in self.presets)
        self.presets[key] = owner
        self.cameras[owner]["presets"].append(
            {
                "id": key,
                "name": raw["name"],
                "remoteToken": raw.get("remote_token", ""),
                "position": raw.get("position"),
            }
        )


def _mode(config: dict) -> dict:
    if config.get("width", 0) == 0:
        require(
            not any(
                config.get(k)
                for k in ("height", "fps_numerator", "media_type", "pixel_format", "native_format")
            )
        )
        require(config.get("fps_denominator", 1) == 1)
        return {}
    return {
        "width": config["width"],
        "height": config["height"],
        "fpsNumerator": config["fps_numerator"],
        "fpsDenominator": config.get("fps_denominator", 1),
        "pixelFormat": config["pixel_format"],
        "mediaType": config["media_type"],
        "nativeFormat": config.get("native_format", ""),
    }
