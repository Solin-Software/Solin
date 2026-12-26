"""Qualify the app's own Qt libraries, native surface and supervised decoder."""

import json
import os
import signal
import subprocess
import sys
from contextlib import suppress
from pathlib import Path

import pytest


def _run(command: list[Path | str], cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    if sys.platform == "win32":
        from tests.support.windows_process import run_windows_process_tree

        return run_windows_process_tree(command, cwd=cwd, env=env, timeout=75)

    # AppImage and the desktop can both spawn children. Bound the entire process group.
    with subprocess.Popen(
        command,
        cwd=cwd,
        env=env,
        start_new_session=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
    ) as process:
        try:
            stdout, stderr = process.communicate(timeout=75)
        except BaseException:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            raise
        return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


def verify_graphics(executable: Path, cwd: Path, env: dict[str, str]) -> None:
    video = Path(__file__).resolve().parents[1] / "fixtures/media_extract/video.mp4"
    result = _run([executable, "--verify-graphics-runtime", video], cwd, env)
    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(result.stdout)
    assert report["schema"] == "solin.graphics.v1"
    assert report["platform"] == {"win32": "windows", "darwin": "cocoa", "linux": "xcb"}[sys.platform]
    assert report["renderer"] and report["device"]
    description = f"{report['platform']} / {report['renderer']} / {report['device']}"
    print(f"Graphics qualification: {description}. Video decode and playback passed.")
    if report["status"] == "unsupported":
        assert report["reason"]
        pytest.skip(f"{description}: {report['reason']}")
    assert report["status"] == "passed", report
