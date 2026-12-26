"""The macOS diagnostic must never fall through to a user session or worker."""

import json
import subprocess
import sys
from unittest.mock import Mock

import pytest

from solin import bootstrap
from solin.core.media.paths import runtime_root
from solin.core.media.protocol import SIDECAR_ARGUMENT

_ROLE = "--verify-macos-runtime"


@pytest.mark.parametrize(
    "arguments", [[_ROLE + "=x"], [_ROLE, _ROLE], [SIDECAR_ARGUMENT, _ROLE], [_ROLE, "file"]]
)
def test_bad_arguments_do_not_launch_the_desktop_or_sidecar(arguments, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["Solin", *arguments])
    monkeypatch.setattr(bootstrap, "QGuiApplication", Mock(side_effect=AssertionError))
    monkeypatch.setitem(sys.modules, "solin.core.media.sidecar.__main__", None)
    assert bootstrap.main() == 2
    assert json.loads(capsys.readouterr().out)["error"] == "ValueError"


@pytest.mark.parametrize("failure", [None, OSError("Missing helper")])
def test_verification_reports_native_failures_separately_from_stdout(failure, monkeypatch, capsys):
    from solin.platform import macos_runtime

    monkeypatch.setattr(sys, "argv", ["Solin", _ROLE])
    monkeypatch.setattr(macos_runtime, "_verify", Mock(side_effect=failure))
    assert bootstrap.main() == (1 if failure else 0)
    captured = capsys.readouterr()
    result = json.loads(captured.out)
    assert result["schema"] == "solin.macos-runtime.v1"
    assert result["ok"] is (failure is None)
    if failure:
        assert result["error"] == "OSError" and str(failure) in captured.err


@pytest.mark.skipif(sys.platform == "darwin", reason="Runs on unsupported platforms")
def test_non_macos_host_rejected_before_loading_native_helpers(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["Solin", _ROLE])
    monkeypatch.setattr(bootstrap, "QGuiApplication", Mock(side_effect=AssertionError))
    assert bootstrap.main() == 1
    assert json.loads(capsys.readouterr().out)["error"] == "RuntimeError"


@pytest.mark.skipif(
    sys.platform != "darwin" or not (runtime_root() / "qml").is_dir(),
    reason="Requires the prepared macOS runtime",
)
def test_prepared_macos_receiver_and_camera_abi(tmp_path):
    result = subprocess.run(
        [sys.executable, "-m", "solin", _ROLE],
        cwd=tmp_path,
        timeout=30,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"schema": "solin.macos-runtime.v1", "ok": True}
