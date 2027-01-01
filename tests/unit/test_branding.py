"""Check generated icons against the checkout and the package under test."""

import json
from pathlib import Path

import pytest
from PIL import Image

import solin
from tests.support.packaging import DOCUMENTS
from tools.branding import icons

_SOURCE = Path(__file__).resolve().parents[2] / "src/solin/resources"
_PACKAGE = Path(solin.__file__).parent / "resources"


def test_generated_artwork_is_current_and_packaged() -> None:
    for path, expected in icons(_SOURCE):
        assert path.read_bytes() == expected, f"Regenerate {path.name} with python -m tools.resources"
        installed = _PACKAGE / path.relative_to(_SOURCE)
        assert installed.read_bytes() == expected, installed


@pytest.mark.parametrize("name", ["icon", *DOCUMENTS])
def test_windows_has_small_and_large_representations(name: str) -> None:
    with Image.open(_PACKAGE / "assets" / f"{name}.ico") as icon:
        sizes = icon.info["sizes"]
        assert {(n, n) for n in (16, 24, 32, 48, 256)} <= sizes


@pytest.mark.parametrize("app", ["media", "timer"])
@pytest.mark.parametrize("prefix", ["", "internet-"])
def test_install_icons_match_the_web_manifest(app: str, prefix: str) -> None:
    root = _PACKAGE / "remote_control" / app
    manifest = json.loads((root / "manifest.webmanifest").read_text(encoding="utf-8"))
    for entry in manifest["icons"]:
        path = root / entry["src"]
        with Image.open(path.with_name(prefix + path.name)) as image:
            assert f"{image.width}x{image.height}" in entry["sizes"].split()
            if entry["purpose"] == "maskable":
                assert not image.has_transparency_data
    with Image.open(root / "icons" / f"{prefix}apple-touch-icon.png") as touch:
        assert touch.size == (180, 180) and not touch.has_transparency_data
