"""Resolve the isolated, prepared media runtime without loading its libraries."""

import os
import sys
from pathlib import Path


def runtime_root() -> Path:
    if "__compiled__" in globals() or getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "runtime"
    if override := os.environ.get("SOLIN_RUNTIME"):
        return Path(override).resolve()
    return Path(__file__).resolve().parents[4] / "build" / "runtime"
