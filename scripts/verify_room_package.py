"""Check the staged native room payload before producing a distributable artifact."""

import argparse
import os
import subprocess
from pathlib import Path

from solin.core.hub.binaries import Helper, executable_name, helper_environment
from solin.version import VERSION
from tools.native.room import GALENE_LICENSE, PROTOCOL_LICENSE, SOURCE

WEB = Path("solin/resources/hosted_meeting_web")


def _check_file(source: Path, target: Path) -> None:
    if not target.is_file() or not target.stat().st_size or target.read_bytes() != source.read_bytes():
        raise RuntimeError(f"Missing or stale room asset: {target}")


def verify(application_dir: Path) -> None:
    """Use the paths that the compiled application opens, including bundle links."""
    root = application_dir.resolve()
    room = root / "runtime/room"
    assets = root / WEB
    for source in PROTOCOL_LICENSE.parent.iterdir():
        if source.is_file():
            _check_file(source, assets / source.name)
    _check_file(PROTOCOL_LICENSE, room / "licenses/galene-protocol-js-LICENCE.txt")
    _check_file(SOURCE / "THIRD_PARTY.md", room / "licenses/solin-galene-bridge-THIRD_PARTY.md")
    notice = room / GALENE_LICENSE
    if not notice.is_file() or not notice.stat().st_size:
        raise RuntimeError(f"Missing Galene notice: {notice}")

    for helper in Helper:
        binary = room / executable_name(helper)
        if binary.is_symlink() or not binary.is_file() or not os.access(binary, os.X_OK):
            raise RuntimeError(f"Missing or non-executable room helper: {binary}")
        command = "version" if helper == Helper.BRIDGE else "-help"
        result = subprocess.run(
            [str(binary), command],
            cwd=room,
            env=helper_environment(),
            capture_output=True,
            check=True,
            timeout=10,
        )
        if helper == Helper.BRIDGE and result.stdout.strip() != VERSION.encode():
            raise RuntimeError("Packaged room bridge version mismatch")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("application_dir", type=Path)
    verify(parser.parse_args().application_dir)
