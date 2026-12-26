"""Verified toolchain inputs and private PyPI runtime for the media sidecar."""

import hashlib
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

from packaging.tags import sys_tags

from .common import ROOT, _publish_runtime


def download(path: Path, url: str, digest: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise RuntimeError(f"Refusing symbolic link: {path}")

    def verify(candidate: Path) -> None:
        with candidate.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                raise RuntimeError(f"SHA-256 verification failed for {path}")

    if path.is_file():
        verify(path)
    else:
        print(f"Fetching {url}", flush=True)
        with tempfile.TemporaryDirectory(dir=path.parent) as directory:
            candidate = Path(directory) / "download"
            with urllib.request.urlopen(url, timeout=120) as response, candidate.open("wb") as output:
                shutil.copyfileobj(response, output)
            verify(candidate)
            candidate.replace(path)
    return path


OBS_VERSION = "33.0.3"
WHEEL_TAGS = {
    ("windows", "x86_64"): "win_amd64",
    ("linux", "x86_64"): "manylinux_2_43_x86_64",
    ("macos", "arm64"): "macosx_13_0_arm64",
    ("macos", "x86_64"): "macosx_13_0_x86_64",
}


def _binding_wheel(cache: Path, tag: str) -> Path:
    """Select the locked wheel matching the OBS sources used for the native modules."""
    name = f"pylibobs-{OBS_VERSION}-py3-none-{tag}.whl"
    with (ROOT / "uv.lock").open("rb") as stream:
        lock = tomllib.load(stream)
    for package in lock.get("package", []):
        if package.get("name") != "pylibobs" or package.get("version") != OBS_VERSION:
            continue
        for wheel in package.get("wheels", []):
            url = wheel.get("url", "")
            if not url.startswith("https://files.pythonhosted.org/") or not url.endswith("/" + name):
                continue
            algorithm, _, digest = wheel.get("hash", "").partition(":")
            if algorithm != "sha256" or len(digest) != 64:
                raise RuntimeError(f"Missing SHA-256 for {name} in uv.lock")
            return download(cache / OBS_VERSION / name, url, digest)
    raise RuntimeError(f"Missing PyPI wheel {name} in uv.lock. Check the native dependency group.")


def stage_wheel(cache: Path, stage: Path, system: str, arch: str) -> Path:
    tag = WHEEL_TAGS[system, arch]
    if not any(t.platform == tag for t in sys_tags()):
        raise RuntimeError(f"This runtime requires {tag}")
    wheel = _binding_wheel(cache, tag)
    with zipfile.ZipFile(wheel) as bundle:
        for member in bundle.infolist():
            if member.filename == f"pylibobs-{OBS_VERSION}.dist-info/licenses/LICENSE":
                package = stage / "pylibobs"
                package.mkdir(parents=True, exist_ok=True)
                (package / "LICENSE").write_bytes(bundle.read(member))
                continue
            if not member.filename.startswith("pylibobs/"):
                continue
            # Recording uses the in-process MP4 output. Do not let the binding
            # copy helper executables next to the host Python.
            if system == "windows" and member.filename.lower().endswith(".exe"):
                continue
            if not (stage / member.filename).resolve().is_relative_to((stage / "pylibobs").resolve()):
                raise RuntimeError(f"Invalid wheel path: {member.filename}")
            path = Path(bundle.extract(member, stage))
            if member.external_attr >> 16 & 0o111:
                path.chmod(path.stat().st_mode | 0o111)
    root = stage / "pylibobs" / "_libs" / system / arch
    if not root.is_dir() or not (stage / "pylibobs" / "__init__.py").is_file():
        raise RuntimeError(f"Missing pylibobs runtime: {root}")
    return root


SDK_VERSION = "2026-07-15"
COMPONENTS = ("avformat", "avcodec", "avutil", "swscale")
PLATFORMS = {"win32": "windows", "linux": "linux", "darwin": "macos"}
ARCHITECTURES = {"amd64": "x86_64", "x86_64": "x86_64", "arm64": "arm64", "aarch64": "arm64"}


@dataclass(frozen=True)
class SdkSpec:
    filename: str
    sha256: str


SDK_SPECS = {
    ("windows", "x86_64"): SdkSpec(
        f"windows-deps-{SDK_VERSION}-x64.zip",
        "6f90e9598fa10cff5ad23cdcfae49b87868c07bf896b02cd464582b4ce2f2ba9",
    ),
    ("macos", "x86_64"): SdkSpec(
        f"macos-deps-{SDK_VERSION}-x86_64.tar.xz",
        "d301f9866f049f8667d45ffbf741b3074af5a19f50a68f4021a3aae9c12ef5cc",
    ),
    ("macos", "arm64"): SdkSpec(
        f"macos-deps-{SDK_VERSION}-arm64.tar.xz",
        "52805d9ccb2417aee124551a36d988d96129afafb6114a2e0512e6d0af546020",
    ),
}


class SdkError(RuntimeError):
    """The helper cannot be built or qualified against the selected runtime."""


def target() -> tuple[str, str]:
    selected = PLATFORMS.get(sys.platform, ""), ARCHITECTURES.get(platform.machine().casefold(), "")
    if selected not in WHEEL_TAGS:
        raise SdkError(f"Unsupported extraction target: {selected}")
    return selected


def matches_sdk(directory: Path, bundle: zipfile.ZipFile) -> bool:
    """Reuse Windows inputs only if every file matches the authenticated archive."""
    if not directory.is_dir() or directory.is_symlink() or directory.is_junction():
        return False
    files = set()
    for path in directory.rglob("*"):
        if path.is_symlink() or path.is_junction():
            return False
        if not path.is_dir():
            files.add(path.relative_to(directory).as_posix())
    for member in bundle.infolist():
        if member.is_dir():
            continue
        if member.filename not in files:
            return False
        files.remove(member.filename)
        path = directory / member.filename
        if path.stat().st_size != member.file_size:
            return False
        with path.open("rb") as local:
            if hashlib.file_digest(local, "sha256").digest() != hashlib.sha256(bundle.read(member)).digest():
                return False
    return not files


def prepare_sdk(target_platform: str, architecture: str, cache: Path) -> Path:
    """Extract verified build inputs; their native runtimes are never installed."""
    if target_platform == "linux":
        result = subprocess.run(
            ["pkg-config", "--variable=includedir", "libavformat"],
            check=True,
            capture_output=True,
            text=True,
        )
        include = Path(result.stdout.strip())
        destination = cache.resolve() / "sdk-linux-x86_64"
        destination.mkdir(parents=True, exist_ok=True)
        for component in COMPONENTS:
            source = include / f"lib{component}"
            if not source.is_dir():
                raise SdkError(f"Install the matching lib{component}-dev package")
            shutil.copytree(source, destination / "include" / f"lib{component}", dirs_exist_ok=True)
        return destination
    spec = SDK_SPECS[target_platform, architecture]
    archive = download(
        cache / spec.filename,
        f"https://github.com/obsproject/obs-deps/releases/download/{SDK_VERSION}/{spec.filename}",
        spec.sha256,
    )
    destination = cache.resolve() / f"sdk-{target_platform}-{architecture}"
    with tempfile.TemporaryDirectory(prefix=".sdk-", dir=cache) as directory:
        staging = Path(directory) / "sdk"
        staging.mkdir()
        if archive.suffix == ".zip":
            with zipfile.ZipFile(archive) as bundle:
                if matches_sdk(destination, bundle):
                    return destination
                for member in bundle.infolist():
                    resolved = (staging / member.filename).resolve()
                    if not resolved.is_relative_to(staging.resolve()):
                        raise SdkError("OBS SDK archive contains an escaping path")
                bundle.extractall(staging)
        else:
            with tarfile.open(archive, "r:xz") as bundle:
                bundle.extractall(staging, filter="data")
        for component in COMPONENTS:
            header = (
                staging
                / "include"
                / f"lib{component}"
                / ("swscale.h" if component == "swscale" else f"{component}.h")
            )
            # libavutil's main installed header is avutil.h.
            library = (
                staging
                / "lib"
                / (f"{component}.lib" if target_platform == "windows" else f"lib{component}.dylib")
            )
            if not header.is_file() or not library.is_file():
                raise SdkError(f"OBS SDK is missing {component} headers or link library")
        if destination.is_symlink() or not destination.is_relative_to(cache.resolve()):
            raise SdkError("OBS SDK cache destination must be a private directory")
        _publish_runtime(staging, destination)
    return destination
