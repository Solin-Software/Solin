"""Runtime capabilities shared by the desktop and its packaged workers."""

import sys

from solin.version import VERSION


def is_packaged() -> bool:
    return "__compiled__" in globals() or bool(getattr(sys, "frozen", False))


def storage_namespace() -> str:
    """Keep source runs separate from installed releases, including packaged workers."""
    return "Solin" if is_packaged() else "SolinDev"


def preview_tools_available() -> bool:
    if not is_packaged():
        return True

    from .version import ReleaseVersion

    version = ReleaseVersion.parse(VERSION)
    return version is not None and version.is_beta
