"""Qualify the delivered application's network and graphics runtimes."""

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


def verify_https(executable: Path, cwd: Path, env: dict[str, str]) -> None:
    # Hide any Python installation's OpenSSL defaults, including on the build host.
    isolated = env | {"SSL_CERT_FILE": str(cwd / "missing.pem"), "SSL_CERT_DIR": str(cwd / "missing")}
    result = _run([executable, "--verify-https-runtime"], cwd, isolated)
    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(result.stdout)
    assert report["schema"] == "solin.https.v1"
    # Even a rate limit or maintenance response requires an authenticated TLS connection.
    for adapter in ("urllib", "aiohttp"):
        assert 100 <= report[adapter] < 600, report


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


def verify_window_capture(command: list[Path | str], cwd: Path, env: dict[str, str]) -> None:
    result = _run([*command, "--verify-graphics-runtime", "--window-capture"], cwd, env)
    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(result.stdout)
    assert report["schema"] == "solin.window-capture.v1"
    assert report["platform"] == {"win32": "windows", "darwin": "cocoa", "linux": "xcb"}[sys.platform]
    assert report["device"] and report["renderer"]
    print(f"Window capture: {report['renderer']} / {report['device']}")
    if report["status"] == "unsupported":
        assert report["reason"]
        pytest.skip(report["reason"])
    assert report["status"] == "passed", report
