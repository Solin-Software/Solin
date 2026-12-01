from __future__ import annotations

import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path
from uuid import uuid4

import pytest
from PySide6.QtCore import QCoreApplication

from scripts.package_qml_runtime import build_qml_archive
from solin.bootstrap.single_instance import SingleInstanceServer
from tests._paths import REPO_ROOT


_LAUNCH = """
import json, runpy, sys
from importlib import import_module
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QSettings, QStandardPaths
from PySide6.QtGui import QKeySequence

root, target, *arguments = sys.argv[1:]
sys.argv = [target, *arguments]
sys.modules["PySide6.QtWidgets"] = None
sys.modules["PySide6.QtQuickWidgets"] = None
sys.modules["solin.bootstrap.application"] = None
from solin.desktop import application
application.package_root = lambda: Path(root)
received_back_shortcuts = None
timeline = application.startup_timeline()
original_mark = timeline.mark

def observe_startup(name, **kwargs):
    global received_back_shortcuts
    result = original_mark(name, **kwargs)
    if name == "qml_root_created":
        app = QCoreApplication.instance()
        engine = app.findChild(application.QQmlApplicationEngine)
        window, = engine.rootObjects()
        received_back_shortcuts = json.loads(window.property("receivedBackShortcuts"))
    return result

timeline.mark = observe_startup
try:
    if target == "solin.desktop":
        runpy.run_module(target, run_name="__main__", alter_sys=True)
    else:
        module, function = target.split(":")
        getattr(import_module(module), function)()
except SystemExit as exit:
    app = QCoreApplication.instance()
    settings = QSettings()
    print(json.dumps({
        "qt_type": type(app).__name__,
        "data": QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation),
        "organization": settings.organizationName(),
        "application": settings.applicationName(),
        "has_language_manager": app.findChild(application.LanguageManager) is not None,
        "back_shortcuts": received_back_shortcuts,
        "engine_released": app.findChild(application.QQmlApplicationEngine) is None,
        "platform_back_bindings": [
            binding.toString(QKeySequence.SequenceFormat.PortableText)
            for binding in QKeySequence.keyBindings(QKeySequence.StandardKey.Back)
        ],
    }))
    raise exit
"""


def _launch_desktop(root: Path, target: str, ipc_name: str, *arguments: str):
    return subprocess.run(
        [sys.executable, "-c", _LAUNCH, str(root), target, *arguments],
        env={
            **os.environ,
            "QT_QPA_PLATFORM": "offscreen",
            "PYTHONPATH": str(REPO_ROOT / "src"),
            "SOLIN_IPC_SERVER_NAME": ipc_name,
        },
        capture_output=True,
        text=True,
        timeout=10,
    )


@pytest.fixture
def desktop_package_root(tmp_path):
    root = tmp_path / "source"
    module = root / "qml" / "Solin" / "Desktop"
    module.mkdir(parents=True)
    (module / "qmldir").write_text("module Solin.Desktop\nWorkspace Workspace.qml\n", encoding="utf-8")
    (module / "Workspace.qml").write_text(
        """
        import QtQuick
        Window {
            readonly property var theme: desktopSession.settings.palette
            required property QtObject desktopSession
            property var backShortcuts
            readonly property string receivedBackShortcuts: JSON.stringify(backShortcuts)
            Timer {
                interval: 0
                running: true
                onTriggered: Qt.exit(theme.bg && theme.surfaceChrome ? 42 : 43)
            }
        }
        """,
        encoding="utf-8",
    )
    return root


@pytest.mark.parametrize("entry", ["module", "gui-script"])
def test_desktop_entry_runs_quick_window_with_separate_settings_and_ipc(
    desktop_package_root, tmp_path, entry
):
    if entry == "gui-script":
        manifest = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        target = manifest["project"]["gui-scripts"]["solin-qml"]
        root = tmp_path / "packaged"
        build_qml_archive(desktop_package_root / "qml", root / "qml" / "solin-qml.rcc")
    else:
        target = "solin.desktop"
        root = desktop_package_root

    from solin.bootstrap.config import default_app_config

    original_identity = default_app_config()
    ipc_name = f"sln-launch-{uuid4().hex[:12]}"
    original = SingleInstanceServer(QCoreApplication.instance(), [], [], server_name=ipc_name)
    assert original.start()
    try:
        process = _launch_desktop(root, target, ipc_name)
    finally:
        original.close()

    assert process.returncode == 42, process.stderr
    identity = json.loads(process.stdout)
    assert identity["qt_type"] == "QGuiApplication"
    assert identity["organization"] != original_identity.qt_organization_name
    assert identity["application"] != original_identity.qt_application_name
    assert Path(identity["data"]).name == identity["application"]
    assert identity["has_language_manager"]
    assert identity["engine_released"]
    assert identity["back_shortcuts"] == [
        binding for binding in identity["platform_back_bindings"] if binding != "Backspace"
    ]


@pytest.mark.parametrize("kind", ["file", "profile", "handoff"])
def test_desktop_module_rejects_requests_without_a_consumer(tmp_path, kind):
    media = tmp_path / "a file.mp4"
    media.touch()
    arguments = {
        "file": [str(media)],
        "profile": ["--profile", "profile with spaces"],
        "handoff": ["--profile-handoff", "invalid-channel"],
    }[kind]
    process = subprocess.run(
        [sys.executable, "-m", "solin.desktop", *arguments],
        cwd=tmp_path,
        env={
            **os.environ,
            "QT_QPA_PLATFORM": "offscreen",
            "PYTHONPATH": str(REPO_ROOT / "src"),
            "SOLIN_IPC_SERVER_NAME": tmp_path.name,
        },
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert process.returncode == 2, process.stderr
    assert "does not accept files or profile arguments" in process.stderr
