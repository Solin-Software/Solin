"""Check the native protocol against Python without a GPU or registered device."""

import json
import os
import subprocess
import sys
from uuid import uuid4

import pytest

from tools.native.common import NATIVE


@pytest.mark.parametrize("arch", ["x64", "x86"])
def test_native_reader_receives_latest_nv12_slot(arch: str) -> None:
    if sys.platform != "win32":
        pytest.skip("Windows DirectShow transport")
    from solin.core.media.sidecar.virtual_camera.windows import broker, transport, win32

    probe = NATIVE / f"virtual-camera-{arch}/Release/solin-virtual-camera-broker-probe.exe"
    if not probe.is_file():
        pytest.skip("Build the DirectShow probes with python -m tools.native virtual-camera")
    name = rf"\\.\pipe\Solin.VirtualCamera.Tests.{uuid4().hex}"
    sid = win32.user_sid()
    session = win32.session_id(os.getpid())
    layout = transport.Layout(18, 8)
    generation = 0x1122334455667788
    with win32.mapping(sid, layout.size) as (path, buffer):
        ring = transport.Ring(buffer, layout, generation)
        endpoint = transport.Endpoint(path, layout, generation, 30)
        # Wrap the three slots and copy from planes with distinct padded strides.
        for sequence in range(1, 6):
            y = memoryview(bytes([sequence]) * (32 * layout.height))
            uv = memoryview(bytes([sequence + 100]) * (24 * layout.height // 2))
            ring.write(y, 32, uv, 24, sequence)
        with broker.serve(name, sid, session, endpoint):
            result = subprocess.run(
                [probe, name, "--first-frame"], capture_output=True, text=True, timeout=15, check=False
            )
        assert result.returncode == 0, result.stdout + result.stderr
        sample = json.loads(result.stdout.splitlines()[-1])
        assert sample["live"] and sample["generation"] == generation
        assert sample["sequence"] == 5
        assert sample["bytes"] == [5, 105]
