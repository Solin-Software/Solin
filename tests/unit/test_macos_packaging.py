"""Exercise the macOS staging boundary with simulated Mach-O tools on every host."""

import plistlib
import subprocess
import sys
from pathlib import Path

import pytest
from PySide6.QtGui import QImage

from scripts import finalize_macos_bundle as macos
from scripts import macos_icons
from scripts.configure_macos_bundle import configure_bundle
from solin.core.releases.manifest import MACOS_MINIMUM_VERSION
from tests.support.packaging import DOCUMENTS

_CORE = "@rpath/QtCore.framework/Versions/A/QtCore"
_QUICK = "/Qt SDK/lib/QtQuick.framework/Versions/A/QtQuick"
_STYLE = "PySide6/qml/QtQuick/Controls/FluentWinUI3/impl/libstyle.dylib"
_SURFACE = "runtime/qml/Solin/Surface/libsolinsurface.dylib"
_RUST = "cryptography/hazmat/bindings/_rust.so"
_ASSETS = Path(__file__).resolve().parents[2] / "src/solin/resources/assets"


def test_finder_icon_rejects_corrupt_small_representation(tmp_path: Path) -> None:
    source = _ASSETS / "icon-512.png"
    iconset = tmp_path / "Solin.iconset"
    macos_icons.write_iconset(source, iconset)
    macos_icons.verify_iconset(source, iconset)
    small = iconset / "icon_16x16.png"
    image = QImage(str(small))
    assert image.width() == 16 and image.hasAlphaChannel()
    image.invertPixels()
    assert image.save(str(small))
    with pytest.raises(ValueError, match="icon_16x16.png"):
        macos_icons.verify_iconset(source, iconset)


def test_iconset_requires_retina_sizes(tmp_path: Path) -> None:
    source = _ASSETS / "icon-512.png"
    iconset = tmp_path / "Solin.iconset"
    macos_icons.write_iconset(source, iconset)
    retina = iconset / "icon_512x512@2x.png"
    assert QImage(str(retina)).width() == 1024
    retina.unlink()
    with pytest.raises(ValueError, match="icon_512x512@2x.png"):
        macos_icons.verify_iconset(source, iconset)


@pytest.mark.skipif(sys.platform != "darwin", reason="Requires Apple's iconutil")
@pytest.mark.parametrize("name", ["icon", *DOCUMENTS])
def test_native_icon_round_trip(tmp_path: Path, name: str) -> None:
    output = tmp_path / f"{name}.icns"
    macos_icons.compile_icon(_ASSETS / f"{name}-1024.png", output)
    assert output.read_bytes().startswith(b"icns")


def test_bundle_declares_capture_and_automation_access(tmp_path: Path) -> None:
    contents = tmp_path / "Contents"
    icons = contents / "Resources"
    icons.mkdir(parents=True)
    for kind in DOCUMENTS:
        (icons / f"{kind}.icns").write_bytes(b"icon")
    plist = contents / "Info.plist"
    plist.write_bytes(plistlib.dumps({"CFBundleExecutable": "main"}))
    configure_bundle(
        tmp_path, short_version="1.0", bundle_version="3", minimum_system_version=MACOS_MINIMUM_VERSION
    )
    info = plistlib.loads(plist.read_bytes())
    assert info["LSMinimumSystemVersion"] == MACOS_MINIMUM_VERSION
    assert info["NSCameraUseContinuityCameraDeviceType"] is True
    for resource in ("Camera", "Microphone", "AudioCapture", "LocalNetwork", "AppleEvents"):
        assert info[f"NS{resource}UsageDescription"].strip()


@pytest.fixture
def distribution(tmp_path: Path) -> Path:
    directory = tmp_path / "Solin.app/Contents/MacOS"
    for name in ("main", "QtCore", "QtQuick", _STYLE, _SURFACE, _RUST, "runtime/room/galene"):
        binary = directory / name
        binary.parent.mkdir(parents=True, exist_ok=True)
        binary.write_bytes(b"\xcf\xfa\xed\xfe")
    return directory


@pytest.mark.parametrize(
    "library",
    [
        "/usr/local/opt/openssl@3/lib/libssl.3.dylib",
        "/opt/homebrew/Cellar/openssl@3/3.6.3/lib/libcrypto.3.dylib",
        "@executable_path/libcrypto.3.dylib",
    ],
)
def test_external_or_python_openssl_in_cryptography_stops_signing(
    monkeypatch, distribution: Path, library: str
) -> None:
    def inspect(command, *, text):
        assert command[-1] == distribution / _RUST
        return f"binding:\n\t{library} (compatibility version 3.0.0, current version 3.0.0)\n"

    monkeypatch.setattr(subprocess, "check_output", inspect)
    with pytest.raises(RuntimeError, match="OpenSSL"):
        macos.finalize(distribution.parents[1], "x86_64")


def test_missing_cryptography_binding_stops_signing(distribution: Path) -> None:
    (distribution / _RUST).unlink()
    with pytest.raises(RuntimeError, match="cryptography"):
        macos.finalize(distribution.parents[1], "arm64")


def test_framework_links_handle_universal_binaries_and_spaces(monkeypatch, tmp_path: Path) -> None:
    output = "\n".join(
        f"\t{library} (compatibility version 6.0.0, current version 6.12.1)"
        for library in (
            _CORE,
            _QUICK,
            "/System/Library/Frameworks/Metal.framework/Metal",
            "@executable_path/QtGui",
        )
    )
    monkeypatch.setattr(subprocess, "check_output", lambda *args, **kwargs: f"{output}\n{output}")
    assert macos.framework_links(tmp_path / "plugin") == {_CORE: "QtCore", _QUICK: "QtQuick"}


def test_flat_links_and_signatures_cover_both_plugin_trees(monkeypatch, distribution: Path) -> None:
    dist = distribution
    for name in ("licenses/solin/LICENSE", "solin/ui/Main.qml", "runtime/room/NOTICE"):
        resource = dist / name
        resource.parent.mkdir(parents=True, exist_ok=True)
        resource.write_text(name)
    # Windows build agents do not always have symlink creation privileges.
    aliases = {}

    def record_alias(path, target, target_is_directory=False):
        assert not Path(target).is_absolute()
        aliases[path] = (path.parent / target).resolve(strict=True)

    monkeypatch.setattr(Path, "symlink_to", record_alias)
    links = {
        dist / "QtCore": {_CORE: "QtCore"},
        dist / "QtQuick": {_QUICK: "QtQuick", _CORE: "QtCore"},
        dist / _STYLE: {_QUICK: "QtQuick"},
        dist / _SURFACE: {_QUICK: "QtQuick"},
    }
    signed = []
    checked = set()

    def run(command, *, check):
        tool, *args, target = command
        if tool == "install_name_tool":
            for path, library in links.pop(target).items():
                assert f"@executable_path/{library}" in args
                if library == target.name:
                    assert "-id" in args
                else:
                    assert path in args and "-change" in args
        elif tool == "lipo":
            assert target == "arm64"
            checked.add(args[0])
        elif tool == "codesign" and "--sign" in args:
            assert not links
            signed.append(target)

    monkeypatch.setattr(macos, "framework_links", lambda binary: links.get(binary, {}))
    monkeypatch.setattr(
        subprocess,
        "check_output",
        lambda *a, **kw: "binding:\n\t/usr/lib/libSystem.B.dylib (compatibility version 1.0.0)",
    )
    monkeypatch.setattr(subprocess, "run", run)
    macos.finalize(dist.parents[1], "arm64")
    resources = dist.parent / "Resources"
    for item in ("licenses", "solin", "runtime/room/NOTICE"):
        assert aliases[dist / item] == resources / item
    assert (resources / "licenses/solin/LICENSE").read_text() == "licenses/solin/LICENSE"
    assert {dist / _SURFACE, dist / _STYLE, dist / "runtime/room/galene"} <= checked
    assert signed[-1] == dist.parents[1]
    assert set(signed[:-1]) == checked - {dist / "main"}


@pytest.mark.parametrize("missing", [True, False])
def test_missing_or_unresolved_dependencies_stop_signing(
    monkeypatch, distribution: Path, missing: bool
) -> None:
    monkeypatch.setattr(macos, "verify_cryptography", lambda directory: None)
    if missing:
        (distribution / "QtQuick").unlink()
    monkeypatch.setattr(
        macos,
        "framework_links",
        lambda binary: {_QUICK: "QtQuick"} if binary == distribution / _SURFACE else {},
    )

    def run(command, *, check):
        assert command[0] == "install_name_tool"

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(RuntimeError, match="Qt dependenc"):
        macos.finalize(distribution.parents[1], "x86_64")
