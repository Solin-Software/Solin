from __future__ import annotations

import json
import os
import runpy
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QFile, QIODevice, QResource

from scripts import package_qml_runtime
from tests._paths import REPO_ROOT


_RUN_QML_RUNTIME = """\
import faulthandler
import sys

faulthandler.dump_traceback_later(20)
try:
    from solin.bootstrap.entrypoint import run
    from solin.ui.qml import loader

    loader.__file__ = sys.argv[1]
    sys.argv[1:] = ["--verify-qml-runtime"]
    run()
finally:
    faulthandler.cancel_dump_traceback_later()
"""


def _run_packaged_qml(tmp_path, *, platform=None, setup="", env=None):
    environment = os.environ | (env or {})
    if platform:
        environment["QT_QPA_PLATFORM"] = platform
    try:
        return subprocess.run(
            [sys.executable, "-c", setup + _RUN_QML_RUNTIME, str(tmp_path / "ui" / "qml" / "loader.py")],
            cwd=REPO_ROOT / "src",
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        stderr = error.stderr or ""
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", errors="replace")
        pytest.fail(f"Packaged QML runtime timed out after {error.timeout:g}s.\n{stderr}")


def test_app_qml_archive_exposes_the_named_modules(tmp_path):
    source_dir = REPO_ROOT / "src" / "solin" / "qml"
    archive = tmp_path / "output with spaces" / "solin-qml.rcc"
    package_qml_runtime.build_qml_archive(source_dir, archive)

    assert QResource.registerResource(str(archive))
    try:
        for relative in ("Solin/qmldir", "Solin/TimerToggle.qml",
                         "Solin/Shell/qmldir", "Solin/Shell/QuickAccessToolbar.qml"):
            resource = QFile(f":/qt/qml/{relative}")
            assert resource.open(QIODevice.OpenModeFlag.ReadOnly)
            try:
                assert bytes(resource.readAll()) == (source_dir / relative).read_bytes()
            finally:
                resource.close()
    finally:
        QResource.unregisterResource(str(archive))


_ALLOW_QML_WORKER_TO_ADVANCE = """\
import faulthandler
from time import monotonic, sleep

from solin.ui.qml import loader

faulthandler.enable()

class ComponentWithWorkerHeadStart(loader.QQmlComponent):
    def __init__(self, *args):
        super().__init__(*args)
        # Let the worker resolve the type before the GUI thread can receive completion.
        deadline = monotonic() + 2
        while self.url().isEmpty() and self.isLoading() and monotonic() < deadline:
            sleep(0.001)

loader.QQmlComponent = ComponentWithWorkerHeadStart

"""


@pytest.mark.parametrize(
    ("affected", "missing", "binding_error", "platform"),
    [
        pytest.param(None, None, False, "offscreen", id="complete-archive"),
        pytest.param(
            None, None, False, "windows", id="complete-archive-windows",
            marks=pytest.mark.skipif(sys.platform != "win32", reason="Requires the Qt Windows platform"),
        ),
        pytest.param("TimerView", "AppPageHeader", False, None, id="timer-missing-resource"),
        pytest.param("WifiReceiveView", "WifiReceiveConnection", False, None, id="wifi-missing-resource"),
        pytest.param("TimerView", None, False, None, id="timer-creation-failure"),
        pytest.param("WifiReceiveView", None, False, None, id="wifi-creation-failure"),
        pytest.param("WifiReceiveView", None, True, None, id="wifi-binding-failure"),
        pytest.param("WifiReceivedMediaCard", None, True, None, id="wifi-card-binding-failure"),
    ],
)
def test_runtime_smoke_qualifies_packaged_timer_and_wifi_pages(
    tmp_path, affected, missing, binding_error, platform,
):
    source_dir = REPO_ROOT / "src" / "solin" / "qml"
    if affected is not None:
        source_dir = shutil.copytree(source_dir, tmp_path / "input")
        if missing is not None:
            (source_dir / "Solin" / f"{missing}.qml").unlink()
        else:
            page = source_dir / "Solin" / f"{affected}.qml"
            qml = page.read_text(encoding="utf-8")
            if binding_error:
                color = (
                    "color: cardHover.hovered ? appTheme.hover : appTheme.surfaceChrome"
                    if affected == "WifiReceivedMediaCard" else "color: appTheme.bg"
                )
                assert color in qml
                qml = qml.replace(color, "color: missingSmokeColor", 1)
            else:
                root = "Rectangle {"
                assert root in qml
                qml = qml.replace(root, f"{root}\n    required property string smokeRequired", 1)
            page.write_text(qml, encoding="utf-8")
    package_qml_runtime.build_qml_archive(source_dir, tmp_path / "qml" / "solin-qml.rcc")
    # Resource registration and QML import caching are process-wide.
    setup = _ALLOW_QML_WORKER_TO_ADVANCE if affected is None else ""
    process = _run_packaged_qml(tmp_path, platform=platform, setup=setup)
    if affected is None:
        assert process.returncode == 0, process.stderr
        result = json.loads(process.stdout)
        assert result["ok"] is True
        for name, module in (
            ("QuickAccessToolbar", "Solin/Shell"),
            ("TimerToggle", "Solin"),
            ("TimerView", "Solin"),
            ("WifiReceiveView", "Solin"),
        ):
            assert result["sources"][name] == f"qrc:/qt/qml/{module}/{name}.qml"
        assert not any(
            line.startswith(("qrc:/qt/qml/", "QQml", "QML "))
            for line in process.stderr.splitlines()
        ), process.stderr
    else:
        assert process.returncode == 1, (process.stdout, process.stderr)
        assert json.loads(process.stdout)["ok"] is False
        assert affected in process.stderr
        expected = missing or ("missingSmokeColor" if binding_error else "smokeRequired")
        assert expected in process.stderr


@pytest.mark.parametrize(
    ("original", "replacement"),
    [
        pytest.param(
            'objectName: "wifiMediaCard"',
            'objectName: "wifiMediaCard"; visible: false',
            id="hidden",
        ),
        pytest.param("width: gallery.cardWidth", "width: 0", id="zero-size"),
        pytest.param(
            'objectName: "wifiMediaCard"',
            'objectName: "wifiMediaCard"; x: gallery.width + 1',
            id="outside-viewport",
        ),
    ],
)
def test_runtime_smoke_rejects_a_created_card_outside_visible_gallery(tmp_path, original, replacement):
    source_dir = shutil.copytree(REPO_ROOT / "src" / "solin" / "qml", tmp_path / "input")
    view = source_dir / "Solin" / "WifiReceiveView.qml"
    qml = view.read_text(encoding="utf-8")
    assert original in qml
    view.write_text(qml.replace(original, replacement, 1), encoding="utf-8")
    package_qml_runtime.build_qml_archive(source_dir, tmp_path / "qml" / "solin-qml.rcc")

    process = _run_packaged_qml(tmp_path, platform="offscreen")

    assert process.returncode == 1, (process.stdout, process.stderr)
    assert json.loads(process.stdout)["ok"] is False
    assert "received-media card is not visible in the gallery viewport" in process.stderr


_CONSUME_LOAD_BUDGET = """\
import sys

from solin.bootstrap import qml_runtime_verification as verification
from solin.ui.qml.loader import QmlLoadHandle, QmlLoadState
from solin.ui.qml.wifi_receive import WifiReceivePage

clock = [0.0]
verification.monotonic = lambda: clock[0]
verification._VERIFICATION_BUDGET_SECONDS = 20
start = QmlLoadHandle.start
cleanup = WifiReceivePage.cleanup
wifi_waits = []
waiting_for_wifi = False

class ObserveLoadTimer(verification.QTimer):
    def start(self, milliseconds):
        if waiting_for_wifi:
            wifi_waits.append(milliseconds)
        super().start(milliseconds)

def consume_budget(handle):
    global waiting_for_wifi
    if handle._type_name in ("TimerToggle", "TimerView"):
        # Charge the time when each load finishes so real compilation speed
        # does not affect how much budget is left for the stalled load.
        def charge_load():
            clock[0] += 9.9
        handle.completed.connect(charge_load)
    if handle._type_name == "WifiReceiveView":
        waiting_for_wifi = True
        handle._set_state(QmlLoadState.LOADING)
        return
    start(handle)

def report_cleanup(page):
    cleanup(page)
    print(f"Wi-Fi cleanup: {page.qml_load_handle.state}", file=sys.stderr)
    print(f"Wi-Fi waits: {wifi_waits}", file=sys.stderr)

verification.QTimer = ObserveLoadTimer
QmlLoadHandle.start = consume_budget
WifiReceivePage.cleanup = report_cleanup

"""


def test_runtime_smoke_cancels_a_load_using_the_remaining_verification_budget(tmp_path):
    source_dir = REPO_ROOT / "src" / "solin" / "qml"
    package_qml_runtime.build_qml_archive(source_dir, tmp_path / "qml" / "solin-qml.rcc")
    temp_directory = tmp_path / "verification-tmp"
    temp_directory.mkdir()

    process = _run_packaged_qml(
        tmp_path,
        platform="offscreen",
        setup=_CONSUME_LOAD_BUDGET,
        env=dict.fromkeys(("TEMP", "TMP", "TMPDIR"), str(temp_directory)),
    )

    assert process.returncode == 1, (process.stdout, process.stderr)
    result = json.loads(process.stdout)
    assert result["schema"] == "solin.qml-runtime.v1"
    assert result["ok"] is False
    assert result["error"] == "TimeoutError"
    assert "Solin.WifiReceiveView" in result["message"]
    assert "Wi-Fi cleanup: cancelled" in process.stderr
    waits = next(line for line in process.stderr.splitlines() if line.startswith("Wi-Fi waits: "))
    (wait_ms,) = json.loads(waits.removeprefix("Wi-Fi waits: "))
    assert 0 < wait_ms < 300
    assert not list(temp_directory.glob("solin-qml-runtime-*"))


def test_find_qt_library_dir_skips_candidates_without_required_frameworks(tmp_path, monkeypatch):
    empty_lib = tmp_path / "PySide6" / "lib"
    framework_lib = tmp_path / "PySide6" / "Qt" / "lib"
    empty_lib.mkdir(parents=True)
    (framework_lib / "QtQuickLayouts.framework").mkdir(parents=True)

    monkeypatch.setattr(
        package_qml_runtime,
        "qt_library_dir_candidates",
        lambda: [empty_lib, framework_lib],
    )

    assert package_qml_runtime.find_qt_library_dir(["QtQuickLayouts.framework"]) == framework_lib


def test_find_qt_library_dir_reports_missing_required_frameworks(tmp_path, monkeypatch):
    empty_lib = tmp_path / "PySide6" / "lib"
    empty_lib.mkdir(parents=True)

    monkeypatch.setattr(
        package_qml_runtime,
        "qt_library_dir_candidates",
        lambda: [empty_lib],
    )

    with pytest.raises(SystemExit, match="PySide6 Qt library directory was not found"):
        package_qml_runtime.find_qt_library_dir(["QtQuickLayouts.framework"])


def test_stage_qt_qml_runtime_copies_selected_modules_without_unused_submodules(tmp_path, monkeypatch):
    source_root = tmp_path / "PySide6" / "qml"
    output_root = tmp_path / "out"
    module_files = {
        "QtQml": ["qmldir", "libqmlplugin.dylib"],
        "QtQml/StateMachine": ["qmldir", "libqtqmlstatemachineplugin.dylib"],
        "QtQml/XmlListModel": ["qmldir", "libqmlxmllistmodelplugin.dylib"],
        "QtQuick": ["qmldir", "libqtquick2plugin.dylib"],
        "QtQuick/Controls": ["qmldir", "libqtquickcontrols2plugin.dylib"],
        "QtQuick/Controls/Basic": ["qmldir", "libqtquickcontrols2basicstyleplugin.dylib"],
        "QtQuick/Controls/Material": ["qmldir", "libqtquickcontrols2materialstyleplugin.dylib"],
        "QtQuick/Effects": ["qmldir", "libeffectsplugin.dylib"],
        "QtQuick/Layouts": ["qmldir", "libqquicklayoutsplugin.dylib"],
        "QtQuick/Templates": ["qmldir", "libqtquicktemplates2plugin.dylib"],
    }
    for module_name, filenames in module_files.items():
        module_dir = source_root.joinpath(*module_name.split("/"))
        module_dir.mkdir(parents=True)
        for filename in filenames:
            (module_dir / filename).write_text(filename, encoding="utf-8")

    monkeypatch.setattr(package_qml_runtime, "find_qt_qml_runtime_dir", lambda: source_root)

    staged = package_qml_runtime.stage_qt_qml_runtime(
        output_root,
        package_qml_runtime.DEFAULT_QT_QML_MODULES,
    )

    assert {path.relative_to(output_root).as_posix() for path in staged} == set(
        package_qml_runtime.DEFAULT_QT_QML_MODULES
    )
    assert (output_root / "QtQml" / "libqmlplugin.dylib").exists()
    assert (output_root / "QtQuick" / "libqtquick2plugin.dylib").exists()
    assert (output_root / "QtQuick" / "Controls" / "libqtquickcontrols2plugin.dylib").exists()
    assert (
        output_root
        / "QtQuick"
        / "Controls"
        / "Basic"
        / "libqtquickcontrols2basicstyleplugin.dylib"
    ).exists()
    assert (output_root / "QtQuick" / "Effects" / "libeffectsplugin.dylib").exists()
    assert (output_root / "QtQuick" / "Layouts" / "libqquicklayoutsplugin.dylib").exists()
    assert (output_root / "QtQuick" / "Templates" / "libqtquicktemplates2plugin.dylib").exists()
    assert not (output_root / "QtMultimedia").exists()
    assert not (output_root / "QtQml" / "StateMachine").exists()
    assert not (output_root / "QtQml" / "XmlListModel").exists()
    assert not (output_root / "QtQuick" / "Controls" / "Material").exists()


def test_nuitka_honors_qml_exclusion_after_discovering_qt_quick():
    pytest.importorskip("nuitka")
    from nuitka.containers.OrderedSets import OrderedSet
    from nuitka.utils.ModuleNames import ModuleName

    plugin_type = runpy.run_path(str(REPO_ROOT / "packaging" / "nuitka" / "pyside6.py"))[
        "SolinPySide6Plugin"
    ]
    plugin = plugin_type(
        include_qt_plugins=(),
        noinclude_qt_plugins=OrderedSet(("qml",)),
        no_qt_translations=False,
        qt_debug_plugins=False,
    )
    plugin.qt_plugins = OrderedSet(("platforms",))

    module = SimpleNamespace(getFullName=lambda: ModuleName("PySide6.QtQuickWidgets"))
    dependencies = tuple(plugin.getImplicitImports(module))

    assert ModuleName("PySide6.QtGui") in dependencies
    assert "platforms" in plugin.getQtPluginsSelected()
    assert "qml" not in plugin.getQtPluginsSelected()


def test_stage_macos_qt_quick_frameworks_stages_flat_runtime_libraries(tmp_path, monkeypatch):
    source_root = tmp_path / "PySide6" / "Qt" / "lib"
    output_root = tmp_path / "out"
    required = package_qml_runtime.MACOS_QT_RUNTIME_FRAMEWORKS
    for name in required + [
        "NotQt.framework",
        "QtPdf.framework",
        "QtQuickControls2Material.framework",
        "QtQuickControls2Universal.framework",
    ]:
        framework = source_root / name
        binary = framework / "Versions" / "A" / name.removesuffix(".framework")
        binary.parent.mkdir(parents=True)
        binary.write_text(name, encoding="utf-8")

    monkeypatch.setattr(package_qml_runtime, "find_qt_library_dir", lambda _patterns: source_root)

    staged = package_qml_runtime.stage_macos_qt_quick_frameworks(output_root)

    staged_names = {path.name for path in staged}
    assert {name.removesuffix(".framework") for name in required} == staged_names
    assert (output_root / "QtQml").read_text(encoding="utf-8") == "QtQml.framework"
    assert (output_root / "QtOpenGL").read_text(encoding="utf-8") == "QtOpenGL.framework"
    assert (output_root / "QtQmlMeta").read_text(encoding="utf-8") == "QtQmlMeta.framework"
    assert not (output_root / "NotQt.framework").exists()
    assert not (output_root / "QtPdf.framework").exists()
    assert not (output_root / "QtQuickControls2Material").exists()
    assert not (output_root / "QtQuickControls2Universal").exists()
    assert not any(output_root.glob("*.framework"))


def test_stage_macos_qt_quick_frameworks_reports_missing_required_dependency(tmp_path, monkeypatch):
    source_root = tmp_path / "PySide6" / "Qt" / "lib"
    (source_root / "QtCore.framework").mkdir(parents=True)

    monkeypatch.setattr(package_qml_runtime, "find_qt_library_dir", lambda _patterns: source_root)

    with pytest.raises(SystemExit, match="Required macOS Qt framework"):
        package_qml_runtime.stage_macos_qt_quick_frameworks(tmp_path / "out")


def test_stage_windows_qt_quick_libraries_includes_required_runtime(
    tmp_path,
    monkeypatch,
):
    source_root = tmp_path / "PySide6"
    source_root.mkdir()
    for name in (
        "opengl32sw.dll",
        "Qt6Multimedia.dll",
        "Qt6MultimediaQuick.dll",
        "Qt6QuickEffects.dll",
        "Qt6QuickLayouts.dll",
    ):
        (source_root / name).write_text(name, encoding="utf-8")
    monkeypatch.setattr(package_qml_runtime, "find_pyside6_dir", lambda: source_root)
    output_root = tmp_path / "out"
    output_root.mkdir()
    existing_dll = output_root / "opengl32sw.dll"
    existing_dll.write_text("packaged by Nuitka", encoding="utf-8")

    staged = package_qml_runtime.stage_windows_qt_quick_libraries(output_root)

    assert {path.name for path in staged} == {
        "opengl32sw.dll",
        "Qt6Multimedia.dll",
        "Qt6MultimediaQuick.dll",
        "Qt6QuickEffects.dll",
        "Qt6QuickLayouts.dll",
    }
    assert existing_dll.read_text(encoding="utf-8") == "packaged by Nuitka"


def test_stage_windows_qt_quick_libraries_requires_software_opengl_fallback(
    tmp_path,
    monkeypatch,
):
    source_root = tmp_path / "PySide6"
    source_root.mkdir()
    (source_root / "Qt6Multimedia.dll").write_text("runtime", encoding="utf-8")
    monkeypatch.setattr(package_qml_runtime, "find_pyside6_dir", lambda: source_root)

    with pytest.raises(SystemExit, match="software OpenGL fallback"):
        package_qml_runtime.stage_windows_qt_quick_libraries(tmp_path / "out")


def test_stage_linux_qt_quick_libraries_copies_only_transitive_qt_dependencies(
    tmp_path,
    monkeypatch,
):
    source_root = tmp_path / "PySide6" / "Qt" / "lib"
    qml_root = tmp_path / "qml"
    output_root = tmp_path / "out"
    source_root.mkdir(parents=True)
    qml_root.mkdir()

    plugin = qml_root / "libqtquickcontrols2plugin.so"
    controls = source_root / "libQt6QuickControls2Impl.so.6"
    templates = source_root / "libQt6QuickTemplates2.so.6"
    unused = source_root / "libQt6Pdf.so.6"
    for binary in (plugin, controls, templates, unused):
        binary.write_text(binary.name, encoding="utf-8")

    dependencies = {
        plugin.resolve(): ["libQt6QuickControls2Impl.so.6", "libc.so.6"],
        controls.resolve(): ["libQt6QuickTemplates2.so.6", "libQt6Core.so.6"],
        templates.resolve(): [],
    }
    (source_root / "libQt6Core.so.6").write_text("core", encoding="utf-8")
    dependencies[(source_root / "libQt6Core.so.6").resolve()] = []

    monkeypatch.setattr(
        package_qml_runtime,
        "find_qt_library_dir",
        lambda _patterns: source_root,
    )
    monkeypatch.setattr(
        package_qml_runtime,
        "linux_shared_library_dependencies",
        lambda binary: dependencies[binary.resolve()],
    )

    staged = package_qml_runtime.stage_linux_qt_quick_libraries(output_root, qml_root)

    assert {path.name for path in staged} == {
        "libQt6Core.so.6",
        "libQt6QuickControls2Impl.so.6",
        "libQt6QuickTemplates2.so.6",
    }
    assert not (output_root / "libQt6Pdf.so.6").exists()
