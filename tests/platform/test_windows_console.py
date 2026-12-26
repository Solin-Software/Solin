"""Exercise the standalone entry point against the actual Windows C runtime."""

import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows CRT stream modes")

_PROBE = r"""
import msvcrt
import os
import runpy
import sys
from types import SimpleNamespace

attached = sys.argv[2] == "attached"
for stream in (sys.stdout, sys.stderr):
    if attached:
        # Nuitka's attach mode selects _O_U8TEXT. Keep the capture pipes for inspection.
        msvcrt.setmode(stream.fileno(), 0x40000)
    stream.isatty = lambda: attached

def main():
    for stream in (sys.stdout, sys.stderr):
        # Narrow native writes must accept odd byte counts as well as even ones.
        os.write(stream.fileno(), b"ab")
        os.write(stream.fileno(), b"xyz")
        if not attached:
            os.write(stream.fileno(), b"\x00\n")
    return 0

sys.modules["solin.bootstrap"] = SimpleNamespace(main=main)
runpy.run_path(sys.argv[1], run_name="__main__")
"""


@pytest.mark.parametrize("mode", ["attached", "redirected"])
def test_native_writes_and_worker_pipes(mode: str):
    entry = Path(__file__).resolve().parents[2] / "main.py"
    result = subprocess.run([sys.executable, "-c", _PROBE, str(entry), mode], capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr
    expected = b"abxyz" if mode == "attached" else b"abxyz\x00\n"
    assert result.stdout == result.stderr == expected
