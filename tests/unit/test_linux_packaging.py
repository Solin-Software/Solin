"""Exercise the AppImage launcher and private dependency policy without a full build."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tools.native import linux

_TEMPLATES = Path(__file__).resolve().parents[2] / "packaging/linux/appimage"


@pytest.mark.skipif(sys.platform != "linux", reason="Requires POSIX launchers")
@pytest.mark.parametrize("search", ["", "/custom/data"])
def test_launcher_preserves_file_selection_and_host_desktop(tmp_path: Path, search: str) -> None:
    root = tmp_path / "Solin AppDir"
    binary = root / "usr/bin/solin"
    binary.parent.mkdir(parents=True)
    shutil.copyfile(_TEMPLATES / "solin", binary)
    binary.chmod(0o755)
    launcher = root / "usr/lib/solin/run-solin"
    launcher.parent.mkdir(parents=True)
    launcher.write_text("""#!/bin/sh
printf '%s\\n' "$XDG_DATA_DIRS" "$@"
""")
    launcher.chmod(0o755)
    files = ["First list.solinplaylist", "Second $layout.solincomposition"]
    env = os.environ | {"APPDIR": str(root), "XDG_DATA_DIRS": search}
    output = subprocess.check_output(["sh", _TEMPLATES / "AppRun", *files], env=env, text=True)
    assert output.splitlines() == [f"{root}/usr/share:{search or '/usr/local/share:/usr/share'}", *files]


def test_missing_provider_fails_without_overwriting_wheel(tmp_path: Path) -> None:
    pinned = tmp_path / "libobs.so.30"
    pinned.write_bytes(b"pinned")
    missing = tmp_path / "missing"
    linux.stage_dependencies(tmp_path, [(pinned.name, missing), ("libGL.so.1", missing)])
    assert pinned.read_bytes() == b"pinned"
    assert not (tmp_path / "libGL.so.1").exists()
    with pytest.raises(RuntimeError, match="missing"):
        linux.stage_dependencies(tmp_path, [("libmissing.so", missing)])
    assert not (tmp_path / "libmissing.so").exists()


@pytest.mark.skipif(
    sys.platform != "linux" or not all(shutil.which(tool) for tool in ("gcc", "readelf", "patchelf", "ldd")),
    reason="Requires the Linux media build toolchain",
)
def test_nested_plugin_relocates_without_build_host_search_paths(tmp_path: Path) -> None:
    root = tmp_path / "private runtime"
    plugin = root / "obs-modules/core/fixture.so"
    plugin.parent.mkdir(parents=True)
    library = root / "libobs.so.30"
    for binary, source, args in (
        (library, "int value(void) { return 42; }", [f"-Wl,-soname,{library.name}"]),
        (plugin, "extern int value(void); int read_value(void) { return value(); }", [str(library)]),
    ):
        subprocess.run(
            ["gcc", "-shared", "-fPIC", "-x", "c", "-", "-x", "none", *args, "-o", binary],
            input=source,
            text=True,
            check=True,
        )
    assert library.name in linux.needed_libraries(plugin)
    linux.relocate_media(root)
    moved = root.rename(tmp_path / "new location")
    assert linux._linked_libraries(moved / plugin.relative_to(root))[library.name] == moved / library.name
