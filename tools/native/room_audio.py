"""Build the static libopus and WebRTC AudioProcessing inputs for cgo."""

import os
import shlex
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

from .common import BUILD, CACHE
from .inputs import download

APM_VERSION = "2.1"
APM_URL = f"https://freedesktop.org/software/pulseaudio/webrtc-audio-processing/webrtc-audio-processing-{APM_VERSION}.tar.xz"
APM_SHA256 = "ae9302824b2038d394f10213cab05312c564a038434269f11dbf68f511f9f9fe"
APM_PC_NAME = "solin-webrtc-apm"  # what native/room/aec.go asks pkg-config for


def pkg_config(*args: str) -> str:
    result = subprocess.run(["pkg-config", *args], capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"pkg-config {' '.join(args)} failed: {result.stderr.strip() or 'opus not found'}")
    return result.stdout.strip()


def static_opus_shim(directory: Path) -> None:
    """Write an ``opus.pc`` that links ``libopus.a`` by path."""

    libdir = Path(pkg_config("--variable=libdir", "opus"))
    archive = libdir / "libopus.a"
    if not archive.is_file():
        raise RuntimeError(f"Static Opus library missing: {archive}")
    cflags = pkg_config("--cflags", "opus")
    extra = " -lm" if sys.platform.startswith("linux") else ""
    shim = directory / "opus.pc"
    shim.write_text(
        "Name: opus\n"
        "Description: libopus, static (solin-galene-bridge build shim)\n"
        f"Version: {pkg_config('--modversion', 'opus')}\n"
        f"Cflags: {cflags}\n"
        f"Libs: {archive.as_posix()}{extra}\n",
        encoding="utf-8",
    )


def _merge_archives(archives: list[Path], output: Path) -> None:
    """One static archive out of several, so cgo can link it without link-order trouble."""

    output.unlink(missing_ok=True)
    if sys.platform == "darwin":
        subprocess.run(["libtool", "-static", "-o", str(output), *map(str, archives)], check=True)
        return
    script = "\n".join(
        [f"CREATE {output.as_posix()}", *(f"ADDLIB {a.as_posix()}" for a in archives), "SAVE", "END", ""]
    )
    subprocess.run(["ar", "-M"], input=script, text=True, check=True)
    subprocess.run(["ranlib", str(output)], check=True)


def build_webrtc_apm(target: str) -> Path:
    """Reuse the static APM archive only after installation completes."""
    root = BUILD / f"webrtc-apm-{APM_VERSION}" / target
    pc_dir = root / "pkgconfig"
    merged = root / "lib/libsolin_webrtc_apm.a"
    pc = pc_dir / f"{APM_PC_NAME}.pc"
    if pc.is_file() and merged.is_file() and (root / "prefix/include").is_dir():
        return pc_dir
    pc.unlink(missing_ok=True)
    tarball = download(CACHE / f"webrtc-audio-processing-{APM_VERSION}.tar.xz", APM_URL, APM_SHA256)
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root) as scratch:
        work = Path(scratch)
        with tarfile.open(tarball) as archive:
            archive.extractall(work, filter="data")
        _compile_apm(work, root / "prefix", merged, pc)
    return pc_dir


def _compile_apm(work: Path, prefix: Path, merged: Path, pc: Path) -> None:
    source = work / f"webrtc-audio-processing-{APM_VERSION}"
    build_dir = work / "build"
    # GCC >= 13 no longer includes <cstdint> transitively; this release relies on it.
    cpp_args, c_args = "-include cstdint", ""
    if sys.platform == "win32":
        # Windows 10 API level, below the one that makes abseil's time zone code include
        # WinRT headers, which MinGW's headers break on (redefinition of IReference<>).
        api = "-D_WIN32_WINNT=0x0A00 -DNTDDI_VERSION=0x0A000000"
        cpp_args, c_args = f"{cpp_args} {api}", api
    else:
        cpp_args, c_args = f"{cpp_args} -fPIC", "-fPIC"
    setup = [
        "meson",
        "setup",
        str(build_dir),
        str(source),
        "--buildtype=release",
        "--default-library=static",
        f"--prefix={prefix}",
        "--libdir=lib",
        "--force-fallback-for=abseil-cpp",
        f"-Dcpp_args={cpp_args}",
        f"-Dc_args={c_args}",
    ]
    print("+", shlex.join(setup), flush=True)
    subprocess.run(setup, check=True)
    subprocess.run(["ninja", "-C", str(build_dir)], check=True)
    subprocess.run(["ninja", "-C", str(build_dir), "install"], check=True, stdout=subprocess.DEVNULL)
    archives = [
        prefix / "lib" / "libwebrtc-audio-processing-2.a",
        *sorted((build_dir / "subprojects").rglob("libabsl_*.a")),
    ]
    merged.parent.mkdir(parents=True, exist_ok=True)
    _merge_archives(archives, merged)
    installed_pc = prefix / "lib" / "pkgconfig"
    env = dict(os.environ, PKG_CONFIG_PATH=str(installed_pc))
    cflags = subprocess.run(
        ["pkg-config", "--cflags", "webrtc-audio-processing-2"],
        env=env,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    runtime = {
        "darwin": "-lc++ -framework CoreFoundation",  # abseil's time zones on Apple
        "win32": "-lstdc++ -lwinmm",
    }.get(sys.platform, "-lstdc++ -lm -lrt -pthread")
    pc.parent.mkdir(parents=True, exist_ok=True)
    pc.write_text(
        f"Name: {APM_PC_NAME}\n"
        f"Description: WebRTC AudioProcessing {APM_VERSION} with abseil, static (solin-galene-bridge)\n"
        f"Version: {APM_VERSION}\n"
        f"Cflags: {cflags} -I{(prefix / 'include').as_posix()}\n"
        f"Libs: {merged.as_posix()} {runtime}\n",
        encoding="utf-8",
    )
