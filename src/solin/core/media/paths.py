"""Resolve the isolated, prepared media runtime without loading its libraries."""

import os
import sys
from pathlib import Path

from solin.core.releases.runtime import is_packaged


def runtime_root() -> Path:
    if is_packaged():
        return Path(sys.executable).resolve().parent / "runtime"
    if override := os.environ.get("SOLIN_RUNTIME"):
        return Path(override).resolve()
    return Path(__file__).resolve().parents[4] / "build" / "runtime"
