from __future__ import annotations

from pathlib import Path
import shlex

import pytest
import yaml

from tests._paths import REPO_ROOT


def _read(relative_path: str) -> str:
    return (REPO_ROOT / Path(relative_path)).read_text(encoding="utf-8")


def test_windows_builds_attach_to_existing_terminal_without_spawning_one():
    for relative_path in (
        "scripts/build_solin.bat",
        ".github/workflows/build-solin-windows.yml",
    ):
        text = _read(relative_path)

        assert "--windows-console-mode=attach" in text
        assert "--windows-console-mode=disable" not in text
        assert "--windows-console-mode=force" not in text


def test_macos_bundle_keeps_finder_launch_gui_only():
    text = _read(".github/workflows/build-solin-macos.yml")

    assert "--macos-create-app-bundle" in text
    assert "--macos-app-console-mode=disable" in text
    assert "--macos-app-console-mode=force" not in text


def test_macos_build_packages_installed_sideview_dependency():
    workflow = _read(".github/workflows/build-solin-macos.yml")
    browser_tab = _read("src/solin/widgets/browser/tab.py")

    assert "--include-package=sideview" in workflow
    assert "src/native_webview_widget" not in workflow
    assert "from sideview import" in browser_tab
    assert '--include-data-files="${SIDEVIEW_DYLIB}=sideview/libsideview_native.dylib"' in workflow


def test_linux_build_uses_shared_script_and_xcb_launcher():
    script = _read("scripts/build_solin.sh")
    workflow = _read(".github/workflows/build-solin-linux.yml")

    assert "libsideview_native.so" in script
    assert "--include-package=sideview" in script
    assert "src/native_webview_widget" not in script
    assert "QT_QPA_PLATFORM=${QT_QPA_PLATFORM:-xcb}" in script
    assert "WEBKIT_DISABLE_DMABUF_RENDERER" not in script
    assert 'rm -f "${DIST_DIR}/PySide6/qt-plugins/imageformats/libqtiff.so"' in script
    assert "xcb_helper_libraries=(" in script
    assert "xdotool_libraries=(" in script
    assert 'export PATH="$APP_DIR/bin${PATH:+:$PATH}"' in script
    assert '"${WORK_ROOT}/main.build"' in script
    assert "bash scripts/build_solin.sh" in workflow
    assert "gstreamer1.0-plugins-bad" not in workflow
    assert "xdotool" in workflow
    configuration = yaml.load(workflow, Loader=yaml.BaseLoader)
    assert configuration["jobs"]["build"]["runs-on"] == "ubuntu-26.04"
    assert "scripts/package_solin_appimage.sh" in workflow
    assert "dist/Solin-${{ env.APP_VERSION }}-linux-x86_64.AppImage" in workflow


@pytest.mark.parametrize(
    "recipe_path",
    [
        "scripts/build_solin.bat",
        "scripts/build_solin.sh",
        ".github/workflows/build-solin-windows.yml",
        ".github/workflows/build-solin-macos.yml",
    ],
)
def test_standalone_build_packages_sideview_quick_component(recipe_path):
    recipe = _read(recipe_path)

    assert "--include-package=sideview" in recipe
    assert '=sideview/quick/SideView.qml"' in recipe


def test_every_standalone_build_includes_and_qualifies_the_libobs_runtime():
    for relative in (
        "scripts/build_solin.bat", "scripts/build_solin.sh",
        ".github/workflows/build-solin-windows.yml", ".github/workflows/build-solin-macos.yml",
    ):
        recipe = _read(relative)
        assert "--include-package=pylibobs" in recipe
        assert "package_libobs_runtime.py" in recipe
        assert "--application-dir" in recipe and "--executable" in recipe
        assert "QtMultimedia" not in recipe


def test_every_build_and_quality_environment_bootstraps_media_extraction_before_consumers():
    for relative in (
        "scripts/build_solin.bat", "scripts/build_solin.sh",
        ".github/workflows/build-solin-windows.yml", ".github/workflows/build-solin-macos.yml",
        ".github/workflows/quality.yml",
    ):
        recipe = _read(relative)
        assert "build_media_extract.py" in recipe
        assert "build_media_playback.py" in recipe
        consumer = "python scripts/typecheck.py" if relative.endswith("quality.yml") else "--include-package=pylibobs"
        assert recipe.index("build_media_extract.py") < recipe.index(consumer)
        assert recipe.index("build_media_playback.py") < recipe.index(consumer)
    script = _read("scripts/build_solin.sh")
    for component in ("avcodec", "avformat", "avutil", "swscale"):
        assert f"lib{component}-dev" in script


def test_windows_builds_qualify_the_corrected_core_before_packaging_or_tests():
    for relative in (
        "scripts/build_solin.bat", ".github/workflows/build-solin-windows.yml",
        ".github/workflows/quality.yml",
    ):
        recipe = _read(relative)
        consumer = "python scripts/typecheck.py" if relative.endswith("quality.yml") else "--include-package=pylibobs"
        assert recipe.index("build_obs_runtime.py") < recipe.index(consumer)


def test_macos_installs_requirements_before_native_builds():
    configuration = yaml.load(_read(".github/workflows/build-solin-macos.yml"), Loader=yaml.BaseLoader)
    steps = configuration["jobs"]["build"]["steps"]
    dependencies = next(index for index, step in enumerate(steps)
                        if "requirements-dev.txt" in step.get("run", ""))
    for script in ("build_media_extract.py", "build_media_playback.py"):
        native_build = next(index for index, step in enumerate(steps)
                            if script in step.get("run", ""))
        assert dependencies < native_build


def test_macos_qualifies_final_library_layout_before_signing_and_disk_image():
    workflow = _read(".github/workflows/build-solin-macos.yml")
    qualify = workflow.index("- name: Stage and qualify packaged libobs runtime")
    assert workflow.index("- name: Normalize macOS Qt QML runtime links") < qualify
    assert workflow.index("- name: Verify QML deployment") < qualify
    assert qualify < workflow.index("- name: Ad-hoc sign app bundle")
    assert qualify < workflow.index("- name: Create DMG")


def test_macos_architecture_validation_places_the_binary_before_variadic_arch_flags():
    workflow = _read(".github/workflows/build-solin-macos.yml")
    assert 'lipo "$binary" -verify_arch "$EXPECTED_ARCH"' in workflow


def test_linux_manual_build_can_qualify_the_release_upgrade_without_a_tag():
    workflow = _read(".github/workflows/build-solin-linux.yml")
    assert "run_release_smoke_tests:" in workflow
    for step in ("Download verified predecessor", "AppImage replacement smoke"):
        block = workflow.split(f"- name: {step}", 1)[1].split("- name:", 1)[0]
        assert "inputs.release || inputs.run_release_smoke_tests" in block


def test_linux_ci_provides_a_graphics_session_for_libobs_build_qualification():
    assert 'xvfb-run --auto-servernum env SOLIN_PYTHON="$(command -v python)" bash scripts/build_solin.sh' in _read(".github/workflows/build-solin-linux.yml")
    quality = _read(".github/workflows/quality.yml")
    assert "mapfile -t libobs_packages < <(bash scripts/build_solin.sh --print-native-packages)" in quality
    assert '"${libobs_packages[@]}"' in quality
    assert "            xauth" in quality and "            xvfb" in quality
    assert "xvfb-run --auto-servernum python -m pytest tests/contract tests/integration tests/e2e" in quality
    assert "xvfb-run --auto-servernum python -m pytest tests/unit" in quality

    configuration = yaml.load(quality, Loader=yaml.BaseLoader)
    playback_steps = [
        step for step in configuration["jobs"]["platforms"]["steps"]
        if "scripts/build_media_playback.py" in step.get("run", "")
    ]
    commands = {step.get("if"): shlex.split(step["run"]) for step in playback_steps}
    assert len(playback_steps) == len(commands) == 2
    assert commands["runner.os == 'Linux'"] == [
        "xvfb-run", "--auto-servernum", "python", "scripts/build_media_playback.py",
    ]
    assert commands["runner.os != 'Linux'"] == ["python", "scripts/build_media_playback.py"]


@pytest.mark.parametrize("name,job", [
    ("quality.yml", "platforms"),
    ("build-solin-windows.yml", "build"),
    ("build-solin-linux.yml", "build"),
    ("build-solin-macos.yml", "build"),
])
def test_delivery_and_quality_install_published_requirements(name, job):
    recipe = _read(f".github/workflows/{name}")
    configuration = yaml.load(recipe, Loader=yaml.BaseLoader)
    commands = "\n".join(step.get("run", "") for step in configuration["jobs"][job]["steps"])
    installs = [shlex.split(line) for line in commands.splitlines()
                if "pip install" in line and "requirements-dev.txt" in line]
    assert installs
    assert all("-r" in command and command[command.index("-r") + 1] == "requirements-dev.txt"
               for command in installs)
    for source_bootstrap in (
        "PYLIBOBS_SOURCE_REF", "build_pylibobs.py", ".pylibobs-wheel",
        "git+", "fetch_libs.py", "PYLIBOBS_ALLOW_SYSTEM_LIBOBS",
    ):
        assert source_bootstrap not in recipe
    for override in ("--find-links", "--no-index", "--force-reinstall"):
        assert override not in commands
