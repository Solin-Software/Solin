"""Fetch the third-party hosted-meeting helper: Galene, built from source.

**Galene** (MIT) is a pure-Go program: it is built from the pinned tag with
``CGO_ENABLED=0``, so any platform can be cross-compiled from any host.

It lands in ``build/hosted-meeting/<platform>/`` (``linux-amd64``, ``windows-amd64``,
``darwin-arm64``, …) with their licence texts under ``licenses/``, where
``solin.core.hosted_meeting.binaries`` and the packaging scripts look for them.
``solin-galene-bridge`` (which is also the meeting's tunnel to the hub) is built separately
by ``scripts/build_galene_bridge.py`` (it needs cgo and libopus for the target platform).

Usage::

    python scripts/fetch_hosted_meeting_helpers.py [--platform linux-amd64] [--skip-galene]

Requirements: Go and git on PATH for Galene; network access.
"""

from __future__ import annotations

import argparse
import os
import platform as host_platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
GALENE_REPOSITORY = "https://github.com/jech/galene.git"
GALENE_TAG = "galene-1.2.1"


def host_platform_key() -> str:
    system = {"win32": "windows", "darwin": "darwin"}.get(sys.platform, "linux")
    machine = host_platform.machine().lower()
    arch = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}.get(machine, machine)
    return f"{system}-{arch}"


def build_galene(platform_key: str, output: Path) -> None:
    goos, goarch = platform_key.split("-", 1)
    exe = "galene.exe" if goos == "windows" else "galene"
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp) / "galene"
        subprocess.run(["git", "clone", "--quiet", "--depth", "1", "--branch", GALENE_TAG, GALENE_REPOSITORY,
                        str(source)], check=True)
        env = {**os.environ, "CGO_ENABLED": "0", "GOOS": goos, "GOARCH": goarch}
        subprocess.run(["go", "build", "-trimpath", "-ldflags", "-s -w", "-o", str(output / exe), "."],
                       cwd=source, env=env, check=True)
        licenses = output / "licenses"
        licenses.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / "LICENCE", licenses / "galene-LICENCE.txt")
    print(f"galene {GALENE_TAG} -> {output / exe}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--platform", default=host_platform_key())
    parser.add_argument("--output-dir", type=Path, default=None)
    parser.add_argument("--skip-galene", action="store_true")
    args = parser.parse_args()
    output = args.output_dir or REPOSITORY_ROOT / "build" / "hosted-meeting" / args.platform
    output.mkdir(parents=True, exist_ok=True)
    if not args.skip_galene:
        build_galene(args.platform, output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
