"""Shared build locations and platform layout."""

import os
import shutil
import subprocess
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from solin.core.releases.manifest import MACOS_MINIMUM_VERSION

ROOT = Path(__file__).resolve().parents[2]
BUILD = ROOT / "build"
CACHE = BUILD / "dependencies"
NATIVE = BUILD / "native" / "foundation"


def module_binary_path(root: Path, target_platform: str, name: str) -> Path:
    """Locate a module in the OBS 33 runtime supplied by pylibobs."""
    return (
        root
        / {
            "windows": f"core/{name}/{name}.dll",
            "linux": f"obs-modules/core/{name}.so",
            "macos": f"obs-plugins/{name}.dylib",
        }[target_platform]
    )


def module_data_path(root: Path, target_platform: str, name: str) -> Path:
    """Locate resources alongside the runtime's native module layout."""
    return (
        root
        / {
            "windows": f"core/{name}/data",
            "linux": f"data/obs-modules/core/{name}",
            "macos": f"data/obs-plugins/{name}",
        }[target_platform]
    )


def _retry_windows_sharing(operation: Callable[[], None]) -> None:
    """Bound retries for transient Windows handles; propagate other filesystem errors."""
    for delay in (0.05, 0.1, 0.2, 0.4, 0.8, None):
        try:
            operation()
            return
        except PermissionError as error:
            if os.name != "nt" or error.winerror not in (5, 32, 33) or delay is None:
                raise
            time.sleep(delay)


def _replace_with_retry(source: Path, destination: Path) -> None:
    _retry_windows_sharing(lambda: os.replace(source, destination))


def _publish_runtime(staging: Path, destination: Path) -> None:
    """Replace the complete runtime, restoring the previous payload on publish failure."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    backup = destination.with_name(f".{destination.name}-{uuid.uuid4().hex}.backup")
    had_destination = destination.exists()
    if had_destination:
        _replace_with_retry(destination, backup)
    try:
        _replace_with_retry(staging, destination)
    except OSError:
        if had_destination:
            try:
                _replace_with_retry(backup, destination)
            except OSError as error:
                raise RuntimeError(
                    f"Runtime replacement and rollback failed; previous runtime remains at {backup}"
                ) from error
        raise
    if had_destination:
        _retry_windows_sharing(lambda: shutil.rmtree(backup))


@contextmanager
def build_lock(path: Path) -> Iterator[None]:
    """Prevent concurrent CMake runs from mutating the same build directories."""
    with path.open("a+b") as stream:
        try:
            if os.name == "nt":
                import msvcrt

                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise RuntimeError(f"Cannot acquire native build lock: {path}") from error
        yield


def run(command: list[str]) -> None:
    print("+", subprocess.list2cmdline(command), flush=True)
    subprocess.run(command, cwd=ROOT, check=True)


def compile_project(
    source: Path,
    build: Path,
    system: str,
    arch: str,
    options: list[str],
    prefix: Path | None,
    *,
    tests: bool = True,
) -> None:
    cmake = shutil.which("cmake")
    if not cmake:
        raise RuntimeError("CMake and a native toolchain are required")
    configure = [cmake, "-S", str(source), "-B", str(build), *options]
    if system == "windows":
        configure.extend(["-A", {"x86_64": "x64", "x86": "Win32"}[arch]])
    else:
        configure.append("-DCMAKE_BUILD_TYPE=Release")
    if system == "macos":
        configure.extend(
            [f"-DCMAKE_OSX_ARCHITECTURES={arch}", f"-DCMAKE_OSX_DEPLOYMENT_TARGET={MACOS_MINIMUM_VERSION}"]
        )
    run(configure)
    run([cmake, "--build", str(build), "--config", "Release", "--parallel"])
    if tests:
        ctest = Path(cmake).with_name("ctest.exe" if system == "windows" else "ctest")
        run(
            [str(ctest), "--test-dir", str(build), "-C", "Release", "--output-on-failure", "--no-tests=error"]
        )
    if prefix is not None:
        run([cmake, "--install", str(build), "--config", "Release", "--prefix", str(prefix)])
