"""Locate the hosted-meeting helper executables.

Two helpers ship with Solin: ``galene`` (the media server) and ``solin-galene-bridge``
(program publisher, commenter-audio player and the meeting's tunnel to the hub). Packaged builds use the bundled bridge.
Source builds also support environment overrides and the local helper build directory.
"""

from __future__ import annotations

import os
import platform
import sys
from enum import StrEnum
from pathlib import Path

from .hub_access import KEY_ENV


class Helper(StrEnum):
    GALENE = "galene"
    BRIDGE = "solin-galene-bridge"


_ENV = {
    Helper.GALENE: "SOLIN_GALENE",
    Helper.BRIDGE: "SOLIN_GALENE_BRIDGE",
}

_REPO_ROOT = Path(__file__).resolve().parents[4]


def platform_key() -> str:
    """``linux-amd64``, ``windows-amd64``, ``darwin-arm64``…"""

    system = {"win32": "windows", "darwin": "darwin"}.get(sys.platform, "linux")
    machine = platform.machine().lower()
    arch = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}.get(machine, machine)
    return f"{system}-{arch}"


def executable_name(helper: Helper) -> str:
    return f"{helper.value}.exe" if sys.platform == "win32" else helper.value


def helper_environment() -> dict[str, str]:
    """Keep host credentials out of every meeting helper's inherited environment."""
    env = os.environ.copy()
    env.pop(KEY_ENV, None)
    env.pop("SOLIN_TUNNEL_SECRET", None)
    return env


def candidates(helper: Helper) -> list[Path]:
    name = executable_name(helper)
    packaged = getattr(sys, "frozen", False) or "__compiled__" in globals()
    bundled = Path(sys.executable).resolve().parent / "bin" / name
    if packaged and helper == Helper.BRIDGE:
        return [bundled]
    found: list[Path] = []
    override = os.environ.get(_ENV[helper], "").strip()
    if override:
        found.append(Path(override))
    if packaged:
        found.append(bundled)
    found.append(Path(sys.argv[0]).resolve().parent / "bin" / name)
    found.append(_REPO_ROOT / "build" / "hosted-meeting" / platform_key() / name)
    return found


def find_helper(helper: Helper) -> Path | None:
    """The first existing, executable candidate, or ``None``."""

    for path in candidates(helper):
        if path.is_file() and (sys.platform == "win32" or os.access(path, os.X_OK)):
            return path
    return None
