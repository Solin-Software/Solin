"""Helpers never outlive Solin, even when Solin is killed outright.

A tunnel (then frpc) left behind by a killed Solin kept the meeting's tunnel name on the hub, so the
next Solin's tunnel stayed "connecting". A stand-in Solin starts a helper through
``SupervisedProcess`` and is then killed with SIGKILL (no cleanup runs); the helper must go too.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from solin.core.hub.processes import SupervisedProcess

_STAND_IN = """
import sys, time
from solin.core.hub.processes import SupervisedProcess
helper = SupervisedProcess("helper", ["sleep", "60"])
helper.start(wait=True)
print(helper.pid, flush=True)
time.sleep(60)
"""


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:  # a zombie waiting for its (gone) parent is not running
        return Path(f"/proc/{pid}/stat").read_text().split()[2] != "Z"
    except OSError:
        return False


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="prctl(PR_SET_PDEATHSIG) is Linux")
def test_a_helper_does_not_outlive_a_killed_solin():
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[2] / "src"))
    solin = subprocess.Popen([sys.executable, "-c", _STAND_IN], stdout=subprocess.PIPE, text=True, env=env)
    try:
        assert solin.stdout is not None
        helper_pid = int(solin.stdout.readline())
        assert _alive(helper_pid)
        solin.kill()
        solin.wait(5)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and _alive(helper_pid):
            time.sleep(0.05)
        assert not _alive(helper_pid)
    finally:
        if solin.poll() is None:
            solin.kill()


def test_stop_during_launch_cannot_leave_a_running_child():
    entered = threading.Event()
    release = threading.Event()

    def startup() -> bytes:
        entered.set()
        assert release.wait(5)
        return b"data"

    helper = SupervisedProcess(
        "launch-test", [sys.executable, "-c", "import sys; sys.stdin.read()"], startup_input=startup
    )
    helper.start(wait=False)
    assert entered.wait(5)
    try:
        helper.stop(timeout=0)
        assert not helper.start(wait=False)
    finally:
        release.set()
        helper.stop()
