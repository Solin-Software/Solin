"""The browser probe borrows a fresh profile until all native helpers exit."""

import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from solin import bootstrap


@pytest.mark.parametrize("args", [[], ["."], ["one", "two"]])
def test_invalid_browser_probe_never_opens_a_profile(monkeypatch, args):
    monkeypatch.setattr(sys, "argv", ["Solin", "--verify-browser-runtime", *args])
    monkeypatch.setattr(bootstrap, "QGuiApplication", lambda *_: pytest.fail("Opened the desktop"))
    assert bootstrap.main() == 2


def test_supervisor_owns_webview_profile_until_job_exit(tmp_path: Path):
    if sys.platform != "win32" or os.getenv("SOLIN_TEST_BROWSER") != "1":
        pytest.skip("Requires native WebView2")

    from tests.support.windows_process import run_windows_process_tree

    with TemporaryDirectory() as directory:
        profile = Path(directory) / "browser profile"
        result = run_windows_process_tree(
            [sys.executable, "-m", "solin", "--verify-browser-runtime", profile], cwd=tmp_path, timeout=35
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert any(profile.iterdir())
    assert not profile.exists()
