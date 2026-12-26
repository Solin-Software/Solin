"""Locate the prepared native helpers and isolate their environment."""

from __future__ import annotations

import os
import sys
from enum import StrEnum
from pathlib import Path

from solin.core.media.paths import runtime_root
from solin.core.releases.runtime import is_packaged

from .hub_access import KEY_ENV


class Helper(StrEnum):
    GALENE = "galene"
    BRIDGE = "solin-galene-bridge"


_ENV = {
    Helper.GALENE: "SOLIN_GALENE",
    Helper.BRIDGE: "SOLIN_GALENE_BRIDGE",
}


def executable_name(helper: Helper) -> str:
    return f"{helper.value}.exe" if sys.platform == "win32" else helper.value


def helper_environment() -> dict[str, str]:
    """Keep host credentials out of every helper's inherited environment."""
    env = os.environ.copy()
    env.pop(KEY_ENV, None)
    env.pop("SOLIN_TUNNEL_SECRET", None)
    return env


def candidates(helper: Helper) -> list[Path]:
    name = executable_name(helper)
    bundled = runtime_root() / "room" / name
    if not is_packaged() and (override := os.environ.get(_ENV[helper], "").strip()):
        return [Path(override), bundled]
    return [bundled]


def find_helper(helper: Helper) -> Path | None:
    """The first existing, executable candidate, or ``None``."""

    for path in candidates(helper):
        if path.is_file() and (sys.platform == "win32" or os.access(path, os.X_OK)):
            return path
    return None


def find_bridge() -> Path | None:
    """Locate the compiled bridge without requiring a Galene installation or a running room."""
    return find_helper(Helper.BRIDGE)
