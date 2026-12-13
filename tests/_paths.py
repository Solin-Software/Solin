from __future__ import annotations

import os
from pathlib import Path


def _repo_root() -> Path:
    for parent in Path(__file__).resolve().parents:
        if (parent / "pyproject.toml").is_file():
            return parent
    raise RuntimeError("Could not locate repository root from tests package.")


REPO_ROOT = _repo_root()
MEDIA_EXTRACT_FIXTURES = REPO_ROOT / "tests" / "fixtures" / "media_extract"


def checkout_python_env(**overrides: str) -> dict[str, str]:
    """Give child interpreters access to the checkout source and test packages."""
    environment = {**os.environ, **overrides}
    paths = [str(REPO_ROOT / "src"), str(REPO_ROOT)]
    if inherited := environment.get("PYTHONPATH"):
        paths.append(inherited)
    environment["PYTHONPATH"] = os.pathsep.join(paths)
    return environment
