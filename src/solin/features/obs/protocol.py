"""JSON messages for OBS WebSocket RPC version 1 (WebSocket v5)."""

import json
from base64 import b64encode
from enum import IntEnum, StrEnum
from hashlib import sha256


class Op(IntEnum):
    HELLO = 0
    IDENTIFY = 1
    IDENTIFIED = 2
    EVENT = 5
    REQUEST = 6
    RESPONSE = 7


class Request(StrEnum):
    SCENES = "GetSceneList"
    VIDEO_SETTINGS = "GetVideoSettings"
    SCREENSHOT = "GetSourceScreenshot"
    PROGRAM = "GetCurrentProgramScene"
    SCENE = "SetCurrentProgramScene"
    RECORD_STATUS = "GetRecordStatus"
    START_RECORD = "StartRecord"
    STOP_RECORD = "StopRecord"


class PasswordRequired(ValueError):
    pass


def identify(hello: dict, password: str) -> dict:
    version = hello.get("rpcVersion")
    if type(version) is not int or version < 1:
        raise ValueError("Unsupported OBS RPC version.")
    # General, Scenes, Outputs, and Config (scene collection transitions).
    data: dict[str, object] = {"rpcVersion": 1, "eventSubscriptions": 1 | 2 | 4 | 64}
    auth = hello.get("authentication")
    if auth is not None:
        if not isinstance(auth, dict):
            raise ValueError("Invalid OBS authentication payload.")
        salt, challenge = auth.get("salt"), auth.get("challenge")
        if not isinstance(salt, str) or not salt or not isinstance(challenge, str) or not challenge:
            raise ValueError("Incomplete OBS authentication challenge.")
        if not password:
            raise PasswordRequired
        secret = b64encode(sha256((password + salt).encode()).digest())
        data["authentication"] = b64encode(sha256(secret + challenge.encode()).digest()).decode("ascii")
    return data


def decode(text: str) -> tuple[int, dict]:
    message = json.loads(text)
    if not isinstance(message, dict):
        raise ValueError("Invalid OBS message.")
    op, data = message.get("op"), message.get("d")
    if type(op) is not int or not isinstance(data, dict):
        raise ValueError("Invalid OBS message.")
    return op, data


def encode(op: Op, data: dict) -> str:
    return json.dumps({"op": op, "d": data}, separators=(",", ":"))
