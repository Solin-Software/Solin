"""Headless runtime qualification and packaging of Windows UIA bindings."""

import json
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts import prepare_zoom_bindings
from solin.features.zoom.protocol import ZOOM_AUTOMATION_ARGUMENT
from solin.platform.windows.zoom import runtime_verification

_CONTROLS = "solin.platform.windows.zoom.controls"
_ROLE = "--verify-zoom-runtime"


@pytest.mark.parametrize(
    "interfaces",
    [
        {"CUIAutomation8": object(), "IUIAutomation2": object()},
        {"CUIAutomation8": object()},
        {"IUIAutomation2": object()},
    ],
)
def test_binding_preparation_checks_both_interfaces_in_the_packaged_directory(
    monkeypatch, tmp_path, interfaces
):
    client = SimpleNamespace(GetModule=Mock(return_value=SimpleNamespace(**interfaces)))
    modules = {
        "comtypes.client": client,
        "comtypes.gen": SimpleNamespace(__file__=str(tmp_path / "__init__.py")),
    }
    monkeypatch.setattr(prepare_zoom_bindings, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(prepare_zoom_bindings, "import_module", modules.__getitem__)
    if len(interfaces) == 2:
        prepare_zoom_bindings.main()
    else:
        with pytest.raises(SystemExit):
            prepare_zoom_bindings.main()
    assert client.gen_dir == str(tmp_path.resolve())
    client.GetModule.assert_called_once_with("UIAutomationCore.dll")


@pytest.mark.parametrize(
    "arguments",
    [
        [],
        [_ROLE + "=extra"],
        [_ROLE, "extra"],
        [ZOOM_AUTOMATION_ARGUMENT, _ROLE],
        [_ROLE, _ROLE],
    ],
)
def test_invalid_arguments_fail_before_native_initialization(arguments, monkeypatch, capsys):
    verify = Mock()
    monkeypatch.setattr(runtime_verification, "_verify", verify)
    assert runtime_verification.main(arguments) == 2
    verify.assert_not_called()
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {
        "schema": "solin.zoom-runtime.v1",
        "ok": False,
        "error": "ValueError",
    }
    assert _ROLE in captured.err


@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_unsupported_platform_fails_before_importing_native_runtime(platform, monkeypatch, capsys):
    monkeypatch.setattr(runtime_verification, "sys", SimpleNamespace(platform=platform, stderr=sys.stderr))
    monkeypatch.setitem(sys.modules, _CONTROLS, None)
    assert runtime_verification.main([_ROLE]) == 1
    captured = capsys.readouterr()
    assert json.loads(captured.out)["error"] == "RuntimeError"
    assert "Windows" in captured.err


@pytest.mark.parametrize("failure", [None, ModuleNotFoundError, OSError, RuntimeError])
def test_import_and_native_errors_keep_diagnostics_out_of_json(failure, monkeypatch, capsys):
    monkeypatch.setattr(runtime_verification, "sys", SimpleNamespace(platform="win32", stderr=sys.stderr))
    module = SimpleNamespace(Automation=Mock(side_effect=failure("unavailable"))) if failure else None
    monkeypatch.setitem(sys.modules, _CONTROLS, module)
    assert runtime_verification.main([_ROLE]) == 1
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {
        "schema": "solin.zoom-runtime.v1",
        "ok": False,
        "error": (failure or ModuleNotFoundError).__name__,
    }
    assert ("unavailable" if failure else _CONTROLS) in captured.err


def test_headless_success_only_initializes_automation(tmp_path):
    code = """
import sys
from types import SimpleNamespace
from unittest.mock import Mock

sys.modules["PySide6"] = None
from solin.platform.windows.zoom import runtime_verification
runtime_verification.sys = SimpleNamespace(platform="win32", stderr=sys.stderr)
automation = Mock()
sys.modules["solin.platform.windows.zoom.controls"] = SimpleNamespace(Automation=automation)
status = runtime_verification.main(sys.argv[1:])
automation.assert_called_once_with()
raise SystemExit(status)
"""
    result = subprocess.run(
        [sys.executable, "-c", code, _ROLE],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=15,
        cwd=tmp_path,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"schema": "solin.zoom-runtime.v1", "ok": True}
    assert result.stderr == ""
    assert list(tmp_path.iterdir()) == []
