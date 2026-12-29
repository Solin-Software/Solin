"""Release gates for the Windows standalone distribution."""

import os
import sys
from pathlib import Path

import pytest

if sys.platform != "win32":
    raise pytest.skip.Exception("Windows release checks", allow_module_level=True)

from tests.e2e._runtime import verify_graphics, verify_https
from tests.e2e._windows_package import package_environment, required_file, verify_integrations, verify_startup


def test_packaged_https(tmp_path: Path) -> None:
    verify_https(required_file("SOLIN_PACKAGED_EXE"), tmp_path, package_environment())


def test_packaged_graphics(tmp_path: Path) -> None:
    verify_graphics(required_file("SOLIN_PACKAGED_EXE"), tmp_path, package_environment())


def test_packaged_windows_app(tmp_path: Path) -> None:
    executable = required_file("SOLIN_PACKAGED_EXE")
    verify_integrations(executable, tmp_path)
    if os.getenv("SOLIN_E2E_DESKTOP") == "1":
        verify_startup(executable, tmp_path)
