"""The scheduling policy is process-wide, so observe it from outside a disposable process."""

import subprocess
import sys

import psutil
import pytest

from solin.platform.scheduling import prefer_deadlines


def _policy() -> None:
    prefer_deadlines()
    print("ready", flush=True)
    sys.stdin.read()


@pytest.mark.skipif(sys.platform != "win32", reason="Requires Windows scheduling classes")
def test_deadline_process_outranks_ordinary_work():
    assert sys.platform == "win32"
    with subprocess.Popen(
        [sys.executable, "-m", __name__], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    ) as process:
        assert process.stdout and process.stdout.readline().strip() == "ready"
        # A virtual environment launcher starts the interpreter as its child.
        tree = [psutil.Process(process.pid), *psutil.Process(process.pid).children(recursive=True)]
        assert tree[-1].nice() == psutil.ABOVE_NORMAL_PRIORITY_CLASS
        process.communicate("")


if __name__ == "__main__":
    _policy()
