"""Relocate private ELF dependencies for native preparation and the Linux standalone."""

import argparse
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from .extract import _require_file

_HOST_LIBRARIES = frozenset(
    {
        "libc.so.6",
        "libm.so.6",
        "libdl.so.2",
        "librt.so.1",
        "libpthread.so.0",
        "libutil.so.1",
        "libresolv.so.2",
        "libGL.so.1",
        "libEGL.so.1",
        "libGLX.so.0",
        "libGLdispatch.so.0",
        "libOpenGL.so.0",
        "libglapi.so.0",
        "libgbm.so.1",
        "libvulkan.so.1",
        "libva.so.2",
        "libva-drm.so.2",
        "libva-x11.so.2",
        "ld-linux-x86-64.so.2",
        "ld-linux-aarch64.so.1",
    }
)
_DOCUMENTATION_ROOT = Path("/usr/share/doc")


def _host_library(name: str) -> bool:
    return name in _HOST_LIBRARIES or name.startswith(("libdrm", "libnss_"))


def needed_libraries(binary: Path) -> frozenset[str]:
    """Return direct DT_NEEDED names without loading or executing the ELF file."""
    environment = dict(os.environ)
    environment["LC_ALL"] = "C"
    result = subprocess.run(
        ["readelf", "--dynamic", "--wide", str(binary)],
        check=True,
        capture_output=True,
        env=environment,
    )
    needed = set()
    marker = "Shared library: ["
    for line in result.stdout.decode("utf-8", errors="replace").splitlines():
        if "(NEEDED)" not in line:
            continue
        start = line.find(marker)
        end = line.find("]", start + len(marker)) if start >= 0 else -1
        if start < 0 or end < 0:
            raise RuntimeError(f"Invalid ELF dependency record in {binary}: {line.strip()}")
        name = line[start + len(marker) : end]
        if not name or Path(name).name != name:
            raise RuntimeError(f"Invalid shared-library name: {name}")
        needed.add(name)
    return frozenset(needed)


def _linked_libraries(
    binary: Path,
    *,
    private_root: Path | None = None,
) -> dict[str, Path]:
    needed = needed_libraries(binary)
    environment = dict(os.environ)
    environment.pop("LD_LIBRARY_PATH", None)
    environment.pop("LD_PRELOAD", None)
    environment["LC_ALL"] = "C"
    if private_root is not None:
        private_root = private_root.resolve()
        resolved_binary = binary.resolve()
        search_paths = [private_root]
        if resolved_binary.is_relative_to(private_root):
            search_paths = list(dict.fromkeys((resolved_binary.parent, private_root)))
        environment["LD_LIBRARY_PATH"] = os.pathsep.join(map(str, search_paths))
    result = subprocess.run(
        ["ldd", str(binary)],
        check=True,
        capture_output=True,
        env=environment,
    )
    if b"not found" in result.stdout or b"not found" in result.stderr:
        raise RuntimeError(
            f"Unresolved ELF dependencies in {binary}: "
            + (result.stdout + result.stderr).decode("utf-8", errors="replace")
        )
    libraries = {}
    for line in result.stdout.decode("utf-8").splitlines():
        # ldd paths can contain spaces, including the application directory.
        entry = line.strip().rsplit(" (0x", 1)[0]
        name, separator, location = entry.partition(" => ")
        library = Path(location if separator else entry)
        if not separator:
            name = library.name
        if name in needed and library.is_absolute():
            libraries[name] = library.resolve()
    missing = sorted(needed.difference(libraries))
    if missing:
        raise RuntimeError(f"Unresolved direct ELF dependencies in {binary}: {', '.join(missing)}")
    return libraries


def _copy_dependency_notice(library: Path, root: Path) -> None:
    """Preserve the distribution's copyright notice for each bundled dependency."""
    candidates = [library.as_posix()]
    # Older package records may retain /lib paths on a merged-/usr host.
    if candidates[0].startswith("/usr/lib/"):
        candidates.append(candidates[0].removeprefix("/usr"))
    owner = []
    for candidate in candidates:
        result = subprocess.run(
            ["dpkg-query", "--search", candidate],
            check=False,
            capture_output=True,
        )
        if result.returncode == 0:
            owner = result.stdout.decode("utf-8").splitlines()
            break
    if not owner or ": " not in owner[0]:
        raise RuntimeError(f"No distribution package owns {library}")
    package = owner[0].split(": ", 1)[0].split(":", 1)[0]
    if not package or Path(package).name != package:
        raise RuntimeError(f"Invalid dependency package name: {package}")
    notice = _DOCUMENTATION_ROOT / package / "copyright"
    _require_file(notice)
    destination = root / "licenses" / "system" / package / "copyright"
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(notice, destination)


def _set_rpath(root: Path, binary: Path) -> None:
    relative = os.path.relpath(root, binary.parent)
    rpath = "$ORIGIN" if relative == "." else f"$ORIGIN:$ORIGIN/{relative}"
    subprocess.run(["patchelf", "--set-rpath", rpath, str(binary)], check=True)


def stage_dependencies(root: Path, pending: list[tuple[str, Path]]) -> None:
    """Complete the private graph without replacing providers from the pinned wheel."""
    visited: set[str] = set()
    while pending:
        name, source = pending.pop()
        if name in visited or _host_library(name):
            continue
        visited.add(name)
        destination = root / name
        if destination.exists():
            _require_file(destination)
            continue
        _require_file(source)
        dependencies = _linked_libraries(source, private_root=root)
        with tempfile.NamedTemporaryFile(dir=root, delete=False) as stream:
            candidate = Path(stream.name)
        try:
            shutil.copy2(source, candidate)
            _set_rpath(root, candidate)
            candidate.replace(destination)
        finally:
            candidate.unlink(missing_ok=True)
        _copy_dependency_notice(source, root)
        pending.extend(dependencies.items())


def relocate_media(root: Path) -> None:
    """Resolve OBS plugins as well as FFmpeg, leaving the graphics stack on the host."""
    root = root.resolve()
    _require_file(root / "libobs.so.30")
    pending = []
    for binary in sorted(root.rglob("*.so*")):
        if binary.is_file():
            pending.extend(_linked_libraries(binary, private_root=root).items())
    stage_dependencies(root, pending)
    binaries = sorted({binary.resolve() for binary in root.rglob("*.so*") if binary.is_file()})
    for binary in binaries:
        if not binary.is_relative_to(root):
            raise RuntimeError(f"Library outside staged runtime: {binary}")
        # The playback build embeds the correct $ORIGIN/../.. and records its digest.
        if binary.name != "solin-media-source.so":
            _set_rpath(root, binary)
    for binary in binaries:
        for name, library in _linked_libraries(binary).items():
            if not _host_library(name) and not library.is_relative_to(root):
                raise RuntimeError(f"Unbundled dependency: {binary} -> {name} => {library}")


def relocate(dist: Path) -> None:
    dist = dist.resolve()
    relocate_media(dist / "runtime/pylibobs/_libs/linux/x86_64")
    # Nuitka and the QML staging step share the flat Qt libraries. Both the
    # packaged controls and Solin.Surface must resolve them after relocation.
    modules = [dist / "PySide6/qml", dist / "runtime/qml"]
    _require_file(dist / "runtime/qml/Solin/Surface/libsolinsurface.so")
    _require_file(dist / "PySide6/qml/QtQuick/Controls/FluentWinUI3/qmldir")
    plugins = [binary for directory in modules for binary in directory.rglob("*.so")]
    for binary in [*dist.glob("libQt6*.so*"), *plugins]:
        if not binary.is_symlink():
            _set_rpath(dist, binary)
    for plugin in plugins:
        for name, library in _linked_libraries(plugin).items():
            if name.startswith("libQt6") and not library.is_relative_to(dist):
                raise RuntimeError(f"External Qt dependency: {plugin} -> {library}")
    _linked_libraries(dist / "sideview/libsideview_native.so")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dist", type=Path)
    relocate(parser.parse_args().dist)
