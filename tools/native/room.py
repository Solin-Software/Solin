"""Build and atomically install the local room server and the AEC-enabled media bridge."""

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from solin.version import VERSION

from .common import BUILD, NATIVE, ROOT, _publish_runtime, build_lock
from .room_audio import build_webrtc_apm, static_opus_shim

SOURCE = ROOT / "native/room"
PROTOCOL_LICENSE = ROOT / "src/solin/resources/hosted_meeting_web/protocol.LICENSE.txt"
GALENE_TAG = "galene-1.2.1"
GALENE_REPOSITORY = "https://github.com/jech/galene.git"
SUFFIX = ".exe" if sys.platform == "win32" else ""
GALENE = "galene" + SUFFIX
BRIDGE = "solin-galene-bridge" + SUFFIX
GALENE_LICENSE = Path("licenses/galene-LICENCE.txt")


def _copy(source: Path, destination: Path) -> None:
    if source.is_symlink() or not source.is_file() or not source.stat().st_size:
        raise RuntimeError(f"Missing or invalid room input: {source}")
    shutil.copyfile(source, destination)


def _build_galene(stage: Path, cache: Path | None) -> None:
    if cache is not None:
        _copy(cache / GALENE, stage / GALENE)
        _copy(cache / GALENE_LICENSE, stage / GALENE_LICENSE)
    else:
        with tempfile.TemporaryDirectory(dir=NATIVE) as tmp:
            source = Path(tmp) / "galene"
            subprocess.run(
                [
                    "git",
                    "clone",
                    "--quiet",
                    "--depth",
                    "1",
                    "--branch",
                    GALENE_TAG,
                    GALENE_REPOSITORY,
                    str(source),
                ],
                check=True,
            )
            subprocess.run(
                [
                    "go",
                    "build",
                    "-mod=readonly",
                    "-trimpath",
                    "-ldflags",
                    "-s -w",
                    "-o",
                    str(stage / GALENE),
                    ".",
                ],
                cwd=source,
                env=dict(os.environ, CGO_ENABLED="0"),
                check=True,
            )
            _copy(source / "LICENCE", stage / GALENE_LICENSE)
    binary = stage / GALENE
    binary.chmod(0o755)
    subprocess.run([str(binary), "-help"], check=True, capture_output=True, timeout=10)


def _build_bridge(stage: Path) -> None:
    system, arch = subprocess.check_output(["go", "env", "GOHOSTOS", "GOHOSTARCH"], text=True).splitlines()
    apm = build_webrtc_apm(f"{system}-{arch}")
    with tempfile.TemporaryDirectory(dir=NATIVE) as scratch:
        static_opus_shim(Path(scratch))
        paths = [scratch, str(apm), os.environ.get("PKG_CONFIG_PATH", "")]
        env = dict(os.environ, CGO_ENABLED="1", PKG_CONFIG_PATH=os.pathsep.join(filter(None, paths)))
        # Packaging must never activate opt-in device capture or external test binaries.
        for key in ("SOLIN_BRIDGE_SMOKE", "SOLIN_AEC_PLAYBACK", "SOLIN_AEC_CAPTURE"):
            env.pop(key, None)
        flags = f"-s -w -X main.version={VERSION}"
        if sys.platform == "win32":
            flags += " -extldflags=-static"
        binary = stage / BRIDGE
        options = ["-mod=readonly", "-tags", "nolibopusfile", "-trimpath"]
        subprocess.run(["go", "test", *options, "./..."], cwd=SOURCE, env=env, check=True)
        subprocess.run(
            ["go", "build", *options, "-ldflags", flags, "-o", str(binary), "."],
            cwd=SOURCE,
            env=env,
            check=True,
        )
    if subprocess.check_output([str(binary), "version"], text=True, timeout=10).strip() != VERSION:
        raise RuntimeError("Unexpected room bridge version")


def prepare(application_dir: Path | None, galene_dir: Path | None) -> None:
    """Replace only runtime/room. A failed build leaves the previous pair intact."""
    if application_dir is not None and not application_dir.is_dir():
        raise RuntimeError(f"Missing application directory: {application_dir}")
    runtime = (application_dir or BUILD).absolute() / "runtime"
    destination = runtime / "room"
    if any(
        path.is_symlink() or path.is_junction() or (path.exists() and not path.is_dir())
        for path in (runtime, destination)
    ):
        raise RuntimeError(f"Invalid room runtime destination: {destination}")
    with build_lock(NATIVE / "prepare.lock"):
        runtime.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=runtime, prefix=".room-") as tmp:
            stage = Path(tmp) / "room"
            licenses = stage / "licenses"
            licenses.mkdir(parents=True)
            _copy(SOURCE / "THIRD_PARTY.md", licenses / "solin-galene-bridge-THIRD_PARTY.md")
            _copy(PROTOCOL_LICENSE, licenses / "galene-protocol-js-LICENCE.txt")
            _build_galene(stage, galene_dir)
            _build_bridge(stage)
            _publish_runtime(stage, destination)
    print(f"Room helpers ready at {destination}")
