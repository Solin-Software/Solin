"""Build real archives offline and verify installed resources and runtime defaults."""

from __future__ import annotations

import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import sys
import tarfile
import time
from zipfile import ZipFile

import pytest

from tests._paths import REPO_ROOT


pytestmark = pytest.mark.integration
BUILD_TIMEOUT_SECONDS = 60
BUILD_WHEEL = "import sys; from setuptools import build_meta; build_meta.build_wheel(sys.argv[1])"
BUILD_PREBUILT_WHEEL = """
import runpy
import sys

sys.argv = ['setup.py', 'build', 'bdist_wheel', '--skip-build', '--dist-dir', sys.argv[1]]
runpy.run_path('setup.py', run_name='__main__')
"""


def _build_environment(directory: Path) -> dict[str, str]:
    environment = os.environ.copy()
    environment.pop("PYTHONPATH", None)
    home = directory / ".build-home"
    home.mkdir(exist_ok=True)
    environment.update(HOME=str(home), USERPROFILE=str(home), PIP_NO_INDEX="1", PYTHONDONTWRITEBYTECODE="1")
    return environment


def _run_python(directory: Path, script: str, *arguments: Path) -> None:
    result = subprocess.run(
        [sys.executable, "-c", script, *(str(argument) for argument in arguments)],
        cwd=directory,
        env=_build_environment(directory),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=BUILD_TIMEOUT_SECONDS,
        check=False,
    )
    assert result.returncode == 0, result.stdout


def _copy_project(repository: Path) -> None:
    shutil.copytree(
        REPO_ROOT / "src",
        repository / "src",
        ignore=shutil.ignore_patterns(
            "__pycache__", "*.pyc", "*.egg-info", "*.qm", ".solin-translations*",
        ),
    )
    for filename in ("pyproject.toml", "setup.py", "MANIFEST.in", "README.md", "LICENSE", "NOTICE"):
        shutil.copy2(REPO_ROOT / filename, repository / filename)
    (repository / "scripts").mkdir()
    for filename in ("__init__.py", "setuptools_commands.py", "compile_translations.py"):
        shutil.copy2(REPO_ROOT / "scripts" / filename, repository / "scripts" / filename)


def test_incremental_wheel_delivers_current_package_data_and_excludes_removed_files(tmp_path):
    repository = tmp_path / "repository"
    _copy_project(repository)
    retired = {
        "solin/widgets/retired_wheel_widget.py": "# A widget from the previous revision.\n",
        "solin/qml/Solin/RetiredWheelView.qml": "import QtQuick\nItem {}\n",
    }
    for relative, contents in retired.items():
        (repository / "src" / relative).write_text(contents, encoding="utf-8")
    qml = "solin/qml/Solin/WifiReceiveConnection.qml"
    source_qml = repository / "src" / qml

    first = tmp_path / "first"
    _run_python(repository, BUILD_PREBUILT_WHEEL, first)
    [wheel] = first.glob("*.whl")
    with ZipFile(wheel) as archive:
        assert retired.keys() <= set(archive.namelist())

    build_lib = repository / "build" / "lib"
    for relative in retired:
        (repository / "src" / relative).unlink()
        assert (build_lib / relative).is_file()
    staged_qml = build_lib / qml
    os.utime(staged_qml, (2_000_000_000, 2_000_000_000))
    current_qml = source_qml.read_bytes() + b"\n// Current wheel source\n"
    source_qml.write_bytes(current_qml)

    for name, command in (("isolated", BUILD_WHEEL), ("reused", BUILD_PREBUILT_WHEEL)):
        dist = tmp_path / name
        dist.mkdir()
        _run_python(repository, command, dist)
        [wheel] = dist.glob("*.whl")
        with ZipFile(wheel) as archive:
            files = set(archive.namelist())
            assert archive.read(qml) == current_qml
            assert not (stale := retired.keys() & files), stale
            assert {
                "solin/widgets/__init__.py",
                "solin/qml/Solin/qmldir",
                "solin/resources/translations/solin_en.qm",
            } <= files
    assert all(not (build_lib / relative).exists() for relative in retired)
    assert staged_qml.read_bytes() == current_qml


@pytest.mark.parametrize("reuse_build", [False, True], ids=["isolated", "reused"])
def test_overlapping_wheels_keep_their_built_qml_until_archiving(tmp_path, reuse_build):
    repository = tmp_path / "repository"
    _copy_project(repository)
    # Both invocations use setuptools' same configured build_lib and different delivery directories.
    (repository / "setup.cfg").write_text("[build]\nbuild_lib = build/shared\n", encoding="utf-8")
    qml = "solin/qml/Solin/WifiReceiveConnection.qml"
    source_qml = repository / "src" / qml
    original_qml = source_qml.read_bytes()
    current_qml = original_qml + b"\n// Second wheel source\n"
    built, resume = tmp_path / "built", tmp_path / "resume"
    first, second = tmp_path / "first", tmp_path / "second"
    build_wheel = BUILD_PREBUILT_WHEEL if reuse_build else BUILD_WHEEL
    wait_before_install = """
from pathlib import Path
import sys
import time
from setuptools.command.install_lib import install_lib

install = install_lib.install
def wait(self):
    deadline = time.monotonic() + float(pause_timeout)
    Path(built).touch()
    while not Path(resume).exists():
        if time.monotonic() >= deadline:
            raise TimeoutError('first wheel was not resumed')
        time.sleep(0.05)
    return install(self)

_, dist_dir, built, resume, pause_timeout = sys.argv
install_lib.install = wait
sys.argv = [sys.argv[0], dist_dir]
"""
    with (tmp_path / "first-wheel.log").open("w+b") as log, subprocess.Popen(
        [
            sys.executable, "-c", wait_before_install + build_wheel, str(first), str(built),
            str(resume), str(BUILD_TIMEOUT_SECONDS + 15),
        ],
        cwd=repository, stdout=log, stderr=subprocess.STDOUT,
        env=_build_environment(repository),
    ) as process:
        try:
            deadline = time.monotonic() + 30
            while not built.exists() and process.poll() is None and time.monotonic() < deadline:
                time.sleep(0.05)
            assert built.exists()
            source_qml.write_bytes(current_qml)
            _run_python(repository, build_wheel, second)
        finally:
            resume.touch()
            try:
                process.wait(timeout=50)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
                raise
    assert process.returncode == 0, (tmp_path / "first-wheel.log").read_text(encoding="utf-8", errors="replace")

    [first_wheel] = first.glob("*.whl")
    [second_wheel] = second.glob("*.whl")
    with ZipFile(first_wheel) as archive:
        assert archive.read(qml) == original_qml
    with ZipFile(second_wheel) as archive:
        assert archive.read(qml) == current_qml


def test_skip_build_packages_a_read_only_prebuilt_payload(tmp_path):
    repository = tmp_path / "repository"
    _copy_project(repository)
    prebuilt = tmp_path / "prebuilt"
    build_lib = prebuilt / "lib"
    module = build_lib / "solin" / "__init__.py"
    module.parent.mkdir(parents=True)
    module.write_bytes(b"# prebuilt package\n")
    (repository / "setup.cfg").write_text(f"[build]\nbuild_lib = {build_lib.as_posix()}\n", encoding="utf-8")
    qualification = """
import errno
from pathlib import Path
import runpy
import sys

_, prebuilt, dist = sys.argv
prebuilt = Path(prebuilt).resolve()
open_file = Path.open

def open_read_only(path, mode="r", *args, **kwargs):
    if set(mode) & set("wax+") and path.resolve().is_relative_to(prebuilt):
        raise PermissionError(errno.EACCES, "prebuilt tree is read-only", path)
    return open_file(path, mode, *args, **kwargs)

Path.open = open_read_only
sys.argv = ["setup.py", "bdist_wheel", "--skip-build", "--dist-dir", dist]
runpy.run_path("setup.py", run_name="__main__")
"""
    dist = tmp_path / "dist"
    _run_python(repository, qualification, prebuilt, dist)

    [wheel] = dist.glob("*.whl")
    with ZipFile(wheel) as archive:
        assert archive.read("solin/__init__.py") == module.read_bytes()


def test_editable_wheel_does_not_stage_delivery_catalogs(tmp_path):
    repository = tmp_path / "repository"
    _copy_project(repository)
    artifacts = tmp_path / "editable"
    _run_python(
        repository,
        "import sys; from setuptools import build_meta; build_meta.build_editable(sys.argv[1])",
        artifacts,
    )
    [editable] = artifacts.glob("*.whl")
    with ZipFile(editable) as archive:
        assert any(name.endswith(".pth") for name in archive.namelist())
        assert not any(name.endswith(".qm") for name in archive.namelist())
    assert not list(repository.rglob("*.qm"))


def test_sdist_to_wheel_contains_current_catalogs_and_runs_without_compilation(tmp_path):
    repository = tmp_path / "repository"
    _copy_project(repository)
    source = repository / "src" / "solin" / "resources" / "translations"
    catalogs = {path.stem for path in source.glob("*.ts")}
    locales = {path.stem for path in (source / "locales").glob("*.json")}
    assert len(catalogs) == len(locales) == 18
    assert catalogs == {f"solin_{locale}" for locale in locales}
    # Even accidental source-tree build artifacts must stay out of both archives.
    (source / "solin_en.qm").write_bytes(b"untrusted stale catalog")
    (source / ".solin-translations.json").write_text("{}", encoding="utf-8")
    (source / ".solin-translations.lock").write_bytes(b"\0")

    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    _run_python(
        repository,
        "import sys; from setuptools import build_meta; build_meta.build_sdist(sys.argv[1])",
        artifacts,
    )
    [sdist] = artifacts.glob("*.tar.gz")
    extracted = tmp_path / "extracted"
    with tarfile.open(sdist) as archive:
        files = {PurePosixPath(member.name) for member in archive.getmembers() if member.isfile()}
        source_catalogs = [path for path in files if path.suffix == ".ts"]
        assert len(source_catalogs) == 18
        assert {path.stem for path in source_catalogs} == catalogs
        assert not any(path.suffix == ".qm" for path in files)
        assert not any(part.startswith(".solin-translations") for path in files for part in path.parts)
        archive.extractall(extracted, filter="data")

    [sdist_root] = extracted.iterdir()
    # The unpacked sdist is the only project input to this backend invocation.
    _run_python(
        sdist_root,
        """
from pathlib import Path
import sys
from setuptools import build_meta

artifacts = Path(sys.argv[1])
metadata = artifacts / 'metadata'
metadata.mkdir()
name = build_meta.prepare_metadata_for_build_wheel(str(metadata))
build_meta.build_wheel(str(artifacts), metadata_directory=str(metadata / name))
""",
        artifacts,
    )
    [wheel] = artifacts.glob("*.whl")
    installed = tmp_path / "site-packages"
    with ZipFile(wheel) as archive:
        files = {PurePosixPath(name) for name in archive.namelist() if not name.endswith("/")}
        assert {
            PurePosixPath("solin/qml/Solin/qmldir"),
            PurePosixPath("solin/qml/Solin/AddressQrDialog.qml"),
            PurePosixPath("solin/qml/Solin/SettingsRemoteAddressDialog.qml"),
            PurePosixPath("solin/qml/Solin/TimerToggle.qml"),
            PurePosixPath("solin/qml/Solin/Shell/qmldir"),
            PurePosixPath("solin/qml/Solin/Shell/QuickAccessToolbar.qml"),
            PurePosixPath("solin/resources/remote_control/shared/service-worker.js"),
            PurePosixPath("solin/resources/remote_control/setup/index.html"),
            PurePosixPath("solin/resources/remote_control/setup/style.css"),
            PurePosixPath("solin/resources/remote_control/setup/messages.en.json"),
        } <= files
        translation_root = PurePosixPath("solin/resources/translations")
        payload = {path.relative_to(translation_root) for path in files if path.is_relative_to(translation_root)}
        expected = {PurePosixPath(f"{catalog}.qm") for catalog in catalogs}
        expected.update(PurePosixPath("locales") / f"{locale}.json" for locale in locales)
        assert payload == expected
        assert not any(path.suffix == ".ts" for path in files)
        assert not any(part.startswith(".solin-translations") for path in files for part in path.parts)
        archive.extractall(installed)

    before = {path.relative_to(installed) for path in installed.rglob("*")}
    _run_python(
        tmp_path,
        """
from pathlib import Path
import logging
import os
import sys
from unittest.mock import patch
from urllib.parse import urlsplit

installed = Path(sys.argv[1])
sys.path.insert(0, str(installed))
# Fail immediately if installed resource preparation tries to import the compiler.
sys.modules["solin.core.i18n.compiler"] = None
from solin.bootstrap.translations import prepare_application_catalogs
from solin.bootstrap.config import default_app_config
from solin.core.foundation import constants
from solin.core.foundation.logging_config import LOG_HANDLER_NAME, configure_logging
from solin.core.foundation.resources import application_translation_root, package_root
from solin.core.foundation.settings_store import GlobalSettingsStore, InstallationSettingsStore
from solin.core.profiles.settings import ProfileSettings
from solin.core.scenes import camera_discovery_process, libobs_engine
from PySide6.QtCore import QCoreApplication, QTranslator

assert package_root() == installed / "solin"
assert constants.IS_DEV is False
assert constants.IS_COMPILED is False
assert camera_discovery_process._command() == [
    sys.executable, "-m", "solin.core.scenes.camera_discovery_process",
]
assert constants.QT_APPLICATION_NAME == constants.QT_ORGANIZATION_NAME == "Solin"
assert constants.QSETTINGS_ORG_NAME == "Solin"
assert constants.QSETTINGS_PROFILE_ORG_PREFIX == "Solin_"
assert GlobalSettingsStore.create().settings.namespace.organization == "Solin"
assert InstallationSettingsStore.create().settings.namespace.organization == "Solin"
profile = ProfileSettings.for_profile_id("main_hall")
assert profile.organization == profile.app_settings().settings.namespace.organization == "Solin_main_hall"
assert constants.IPC_SERVER_NAME == "Solin_IPC_v1"
notification_url = urlsplit(constants.NOTIFICATION_API_URL)
assert notification_url.scheme == "https"
assert notification_url.hostname == "solinav.vercel.app"
assert notification_url.path == "/v1/notifications"

# Inspect the factory boundary without starting a supervisor or native runtime.
with patch.object(libobs_engine, "SubprocessSceneEngine", autospec=True) as supervisor:
    assert libobs_engine.create_libobs_scene_engine() is supervisor.return_value
    supervisor.assert_called_once()
    process_config = supervisor.call_args.args[0]
    assert process_config.executable == Path(sys.executable)
    assert process_config.arguments == ("-m", "solin.core.scenes.libobs_sidecar")
    supervisor.return_value.start.assert_not_called()

os.environ.pop("SOLIN_LOG_LEVEL", None)
try:
    configure_logging(installed.parent / "logs")
    assert logging.getLogger().level == logging.INFO
    [handler] = [
        handler for handler in logging.getLogger().handlers
        if handler.name == LOG_HANDLER_NAME
    ]
    assert handler.level == logging.INFO
finally:
    logging.shutdown()

expected = installed / "solin" / "resources" / "translations"
assert application_translation_root() == prepare_application_catalogs() == expected
assert len(list(expected.glob("*.qm"))) == 18
assert len(list((expected / "locales").glob("*.json"))) == 18
app = QCoreApplication([])
default_app_config().apply_to(app)
assert app.applicationName() == app.organizationName() == "Solin"
for catalog in expected.glob("*.qm"):
    translator = QTranslator()
    assert translator.load(str(catalog)), catalog.name
    assert not translator.isEmpty(), catalog.name
    del translator
assert sys.modules["solin.core.i18n.compiler"] is None
""",
        installed,
    )
    assert {path.relative_to(installed) for path in installed.rglob("*")} == before
