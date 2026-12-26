"""Release payload checks exercise both PE formats without a toolchain or installer."""

import hashlib
import json
import shutil
import struct
from pathlib import Path

import pytest

from tools.native import virtual_camera as camera


def _touch(path: Path, content: bytes = b"test") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


def _write_pe(
    path: Path, machine: int, *, imported: str = "KERNEL32.dll", delay_import: bool = False
) -> None:
    binary = bytearray(0x500)
    binary[:2] = b"MZ"
    struct.pack_into("<I", binary, 0x3C, 0x80)
    binary[0x80:0x84] = b"PE\0\0"
    coff = 0x84
    optional_size = 0xF0 if machine == 0x8664 else 0xE0
    struct.pack_into("<HH", binary, coff, machine, 1)
    struct.pack_into("<H", binary, coff + 16, optional_size)
    optional = coff + 20
    struct.pack_into("<H", binary, optional, 0x20B if machine == 0x8664 else 0x10B)
    count_offset, directory_offset = (108, 112) if machine == 0x8664 else (92, 96)
    struct.pack_into("<I", binary, optional + count_offset, 16)
    index = 13 if delay_import else 1
    struct.pack_into("<II", binary, optional + directory_offset + index * 8, 0x1000, 64)
    section = optional + optional_size
    binary[section : section + 8] = b".rdata\0\0"
    struct.pack_into("<IIII", binary, section + 8, 0x300, 0x1000, 0x300, 0x200)
    if delay_import:
        struct.pack_into("<IIIIIIII", binary, 0x200, 1, 0x1080, 0, 0, 0, 0, 0, 0)
    else:
        struct.pack_into("<IIIII", binary, 0x200, 0, 0, 0, 0x1080, 0)
    name = imported.encode("ascii") + b"\0"
    binary[0x280 : 0x280 + len(name)] = name
    _touch(path, bytes(binary))


@pytest.fixture
def application(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    _touch(tmp_path / "Solin.exe")
    monkeypatch.setattr(camera, "NATIVE", tmp_path / "build")
    camera.NATIVE.mkdir()
    monkeypatch.setattr(camera.inputs, "target", lambda: ("windows", "x86_64"))
    monkeypatch.setattr(camera, "_windows_options", list)

    def install(source: Path, build: Path, system: str, arch: str, options: list[str], stage: Path) -> None:
        root = stage / "virtual-camera"
        name = "x64" if arch == "x86_64" else arch
        machine = {"x64": 0x8664, "x86": 0x014C}[name]
        _write_pe(root / name / "solin-virtual-camera.dll", machine, delay_import=name == "x86")
        shutil.copytree(
            source / "third_party", root / "share/licenses/solin-virtual-camera", dirs_exist_ok=True
        )

    monkeypatch.setattr(camera, "compile_project", install)
    return tmp_path


def test_package_matches_installer_and_ships_notices(application: Path) -> None:
    camera.prepare(application, benchmark=False)
    root = application / "native/virtual-camera"
    manifest = json.loads((root / "runtime-manifest.json").read_bytes())
    for arch in ("x64", "x86"):
        path = root / arch / "solin-virtual-camera.dll"
        metadata = manifest["filters"][arch]
        assert metadata["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
        assert metadata["imports"] == ["kernel32.dll"]
    assert len(manifest["licenses"]) == 2
    assert len(list(root.rglob("*.dll"))) == 2


@pytest.mark.parametrize("damage", ["wrong-bitness", "delay-import", "empty-table", "notice", "extra"])
def test_invalid_build_preserves_last_pair(
    application: Path, monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    camera.prepare(application, benchmark=False)
    destination = application / "native/virtual-camera"
    previous = (destination / "runtime-manifest.json").read_bytes()
    build = camera.build

    def damaged(stage: Path, system: str, host: str, *, benchmark: bool) -> None:
        build(stage, system, host, benchmark=benchmark)
        root = stage / "virtual-camera"
        dll = root / "x86/solin-virtual-camera.dll"
        match damage:
            case "wrong-bitness":
                _write_pe(dll, 0x8664)
            case "delay-import":
                _write_pe(dll, 0x014C, imported="VCRUNTIME140.dll", delay_import=True)
            case "empty-table":
                _write_pe(dll, 0x014C, imported="")
            case "notice":
                _touch(root / "share/licenses/solin-virtual-camera/libyuv.LICENSE", b"")
            case "extra":
                _touch(root / "harness.exe")

    monkeypatch.setattr(camera, "build", damaged)
    with pytest.raises(RuntimeError):
        camera.prepare(application, benchmark=True)
    assert (destination / "runtime-manifest.json").read_bytes() == previous
    camera.verify(destination)
    assert list(destination.parent.iterdir()) == [destination]


def test_modified_filter_is_detected(application: Path) -> None:
    camera.prepare(application, benchmark=False)
    root = application / "native/virtual-camera"
    with (root / "x64/solin-virtual-camera.dll").open("ab") as dll:
        dll.write(b"changed")
    with pytest.raises(RuntimeError, match="manifest"):
        camera.verify(root)
