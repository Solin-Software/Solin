"""Translation sources enter sdists; generated Qt catalogs enter delivery artifacts."""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import tomllib
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from threading import Event

import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from setuptools import Distribution
from setuptools.command.bdist_wheel import bdist_wheel
from setuptools.command.build_py import build_py
from setuptools.errors import OptionError

from scripts.setuptools_commands import BdistWheel, BuildPy
from solin.core.i18n import compiler
from tests._paths import REPO_ROOT


RECIPES = (
    ("scripts/build_solin.bat", "%TRANSLATIONS_DIR%"),
    ("scripts/build_solin.sh", "${TRANSLATIONS_DIR}"),
    (".github/workflows/build-solin-windows.yml", "$env:BUILD_DIR/translations/windows"),
    (".github/workflows/build-solin-macos.yml", "${BUILD_DIR}/translations/macos"),
)


@pytest.mark.parametrize(("recipe", "output"), RECIPES)
def test_nuitka_compiles_catalogs_before_packaging_generated_outputs(recipe, output):
    text = (REPO_ROOT / recipe).read_text(encoding="utf-8").replace("\\", "/")
    preparation = text.index("compile_translations.py")
    nuitka = text.index("-m nuitka", preparation)
    assert preparation < nuitka
    assert f'--output-dir "{output}"' in text[:nuitka]
    assert f'--include-data-files="{output}/*.qm=solin/resources/translations/"' in text[nuitka:]
    assert "src/solin/resources/translations/*.qm" not in text
    assert "src/solin/resources/translations/*.ts" not in text
    assert "src/solin/resources/translations/locales=solin/resources/translations/locales" in text


def test_isolated_build_has_the_pinned_qt_compiler_and_excludes_source_catalogs():
    project = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    compiler, = (
        requirement for requirement in map(Requirement, project["build-system"]["requires"])
        if canonicalize_name(requirement.name) == "pyside6-essentials"
    )
    qt, = (
        requirement for requirement in map(Requirement, project["project"]["dependencies"])
        if canonicalize_name(requirement.name) == "pyside6"
    )
    pin, = compiler.specifier
    assert pin.operator == "==" and "*" not in pin.version
    assert compiler.specifier == qt.specifier
    excluded = project["tool"]["setuptools"]["exclude-package-data"]["solin"]
    assert "resources/translations/*.ts" in excluded
    assert "resources/translations/*.qm" in excluded


def test_sdist_carries_sources_and_build_adapters_without_generated_catalogs():
    manifest = (REPO_ROOT / "MANIFEST.in").read_text(encoding="utf-8")
    assert "include setup.py" in manifest
    assert "include scripts/__init__.py scripts/setuptools_commands.py" in manifest
    assert "include scripts/compile_translations.py" in manifest
    assert "recursive-include src/solin/resources/translations *.ts" in manifest
    assert "recursive-exclude src/solin/resources/translations *.qm" in manifest


@pytest.fixture
def build_command(tmp_path_factory, monkeypatch):
    """Exercise setuptools copying with source and output trees owned by this test."""
    # Setuptools memoizes paths, so a removed test directory must not be reused.
    tmp_path = tmp_path_factory.mktemp("translation-wheel")
    home = tmp_path / "build-home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    source = tmp_path / "src" / "solin"
    translations = source / "resources" / "translations"
    locales = translations / "locales"
    locales.mkdir(parents=True)
    (source / "__init__.py").write_text("", encoding="utf-8")
    (translations / "solin_en.ts").write_text("source", encoding="utf-8")
    (translations / "solin_en.qm").write_bytes(b"stale source-tree binary")
    (locales / "en.json").write_text("{}", encoding="utf-8")
    metadata = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    config = metadata["tool"]["setuptools"]
    distribution = Distribution({
        "name": "translation-build-contract",
        "packages": ["solin"],
        "package_dir": {"": str(tmp_path / "src")},
        "package_data": config["package-data"],
        "exclude_package_data": config["exclude-package-data"],
        "include_package_data": False,
    })
    distribution.script_name = str(tmp_path / "setup.py")
    distribution.get_command_obj("build").build_base = str(tmp_path / "build")
    command = BuildPy(distribution)
    command.build_lib = str(tmp_path / "lib")
    command.ensure_finalized()
    return command, translations, tmp_path / "lib" / "solin" / "resources" / "translations"


@pytest.mark.parametrize("keep_temp", [False, True])
def test_explicit_wheel_staging_stays_inside_configured_directory(
    build_command, tmp_path, monkeypatch, caplog, keep_temp,
):
    staging = tmp_path / "explicit wheel directory"
    staging.mkdir()
    module, _, _ = build_command
    distribution = module.distribution
    distribution.cmdclass.update(bdist_wheel=BdistWheel, build_py=BuildPy)
    distribution.script_args = ["bdist_wheel", "--bdist-dir", str(staging)]
    if keep_temp:
        distribution.script_args.append("--keep-temp")
    distribution.parse_command_line()
    wheel = distribution.get_command_obj("bdist_wheel")
    wheel.ensure_finalized()

    def stage_wheel(command):
        payload = Path(command.bdist_dir)
        assert payload.parent.parent == staging
        payload.mkdir()

    monkeypatch.setattr(bdist_wheel, "run", stage_wheel)
    with caplog.at_level(logging.INFO):
        wheel.run()

    assert wheel.bdist_dir == str(staging)
    if keep_temp:
        [workspace] = staging.iterdir()
        assert (workspace / "wheel").is_dir()
        assert str(workspace) in caplog.text
    else:
        assert not list(staging.iterdir())


def test_reused_wheel_shares_the_payload_lock_across_build_caches(build_command, tmp_path, monkeypatch):
    writer, source, _ = build_command
    (source / "solin_en.ts").write_text('<TS version="2.1" language="en"/>', encoding="utf-8")
    distribution = writer.distribution
    distribution.cmdclass.update(bdist_wheel=BdistWheel, build_py=BuildPy)
    build = writer.get_finalized_command("build")
    build.build_lib = writer.build_lib
    lock_directory = Path.home()
    payload_locks = []
    file_lock = compiler.file_lock

    def track_payload_lock(path, *, on_timeout):
        if path.is_relative_to(lock_directory):
            payload_locks.append(path)
        return file_lock(path, on_timeout=on_timeout)

    monkeypatch.setattr(compiler, "file_lock", track_payload_lock)
    writer.run()

    build.build_base = str(tmp_path / "other-translation-cache")
    distribution.script_args = ["bdist_wheel", "--skip-build", "--bdist-dir", str(tmp_path / "wheel")]
    distribution.parse_command_line()
    wheel = distribution.get_command_obj("bdist_wheel")
    wheel.ensure_finalized()

    def install_from_snapshot(command):
        snapshot = Path(command.get_finalized_command("build").build_lib)
        assert snapshot != Path(writer.build_lib)
        assert (snapshot / "solin" / "resources" / "translations" / "solin_en.qm").is_file()

    monkeypatch.setattr(bdist_wheel, "run", install_from_snapshot)
    wheel.run()

    written_lock, reused_lock = payload_locks
    assert written_lock == reused_lock


def test_wheel_build_stages_catalogs_outside_delivery_tree_and_reports_copied_outputs(
    build_command, monkeypatch,
):
    command, source, output = build_command
    # A previous build must not leak excluded inputs into the next wheel.
    output.mkdir(parents=True)
    (output / "solin_deleted.ts").write_text("stale build source", encoding="utf-8")
    (output / "solin_deleted.qm").write_bytes(b"stale build binary")
    (output / ".solin-translations.json").write_text("old manifest", encoding="utf-8")
    (output / ".solin-translations.lock").write_bytes(b"old lock")
    abandoned = output / ".solin-translations-abandoned"
    abandoned.mkdir()
    (abandoned / "solin_deleted.qm").write_bytes(b"interrupted build output")
    compiled = output / "solin_en.qm"
    staging = Path(command.get_finalized_command("build").build_base) / "translations" / "wheel"
    calls = []

    @contextmanager
    def prepared_catalogs(source_dir, output_dir, *, validate_cache):
        calls.append((source_dir, output_dir))
        assert output_dir == staging
        assert not compiled.exists(), "A tracked binary bypassed compilation"
        output_dir.mkdir(parents=True)
        (output_dir / compiled.name).write_bytes(b"current binary")
        (output_dir / ".solin-translations.json").write_text("{}", encoding="utf-8")
        (output_dir / ".solin-translations.lock").write_bytes(b"\0")
        yield [output_dir / compiled.name]

    monkeypatch.setattr(compiler, "prepared_catalogs", prepared_catalogs)
    command.run()

    assert calls == [(source, staging)]
    assert compiled.read_bytes() == b"current binary"
    assert (output / "locales" / "en.json").is_file()
    assert sorted(path.name for path in output.iterdir()) == ["locales", "solin_en.qm"]
    assert (staging / ".solin-translations.json").is_file()
    assert (staging / ".solin-translations.lock").is_file()
    assert str(compiled) in command.get_outputs()
    assert str(staging / compiled.name) not in command.get_outputs()
    assert len(command.get_outputs()) == len(set(command.get_outputs()))


def test_repeated_build_preserves_staging_cache_and_replaces_future_dated_delivery(
    build_command, monkeypatch,
):
    command, source, output = build_command
    qml = source.parents[1] / "qml" / "Solin" / "WheelView.qml"
    qml.parent.mkdir(parents=True)
    qml.write_bytes(b"import QtQuick\nItem {}\n")
    delivered_qml = Path(command.build_lib) / "solin" / "qml" / "Solin" / qml.name
    staging = Path(command.get_finalized_command("build").build_base) / "translations" / "wheel"
    calls = []

    @contextmanager
    def prepared_catalogs(source_dir, output_dir, *, validate_cache):
        calls.append(output_dir)
        manifest = output_dir / ".solin-translations.json"
        lock = output_dir / ".solin-translations.lock"
        catalog = output_dir / "solin_en.qm"
        if len(calls) == 1:
            output_dir.mkdir(parents=True)
            manifest.write_text("cached fingerprint", encoding="utf-8")
            lock.write_bytes(b"stable lock")
            catalog.write_bytes(b"current translation")
        else:
            assert manifest.read_text(encoding="utf-8") == "cached fingerprint"
            assert lock.read_bytes() == b"stable lock"
        yield [catalog]

    monkeypatch.setattr(compiler, "prepared_catalogs", prepared_catalogs)
    command.run()
    delivered = output / "solin_en.qm"
    delivered.write_bytes(b"future dated stale translation")
    os.utime(delivered, (2_000_000_000, 2_000_000_000))
    os.utime(delivered_qml, (2_000_000_000, 2_000_000_000))
    current_qml = b"import QtQuick\nItem { width: 42 }\n"
    qml.write_bytes(current_qml)
    previous_force = command.force

    command.run()

    assert calls == [staging, staging]
    assert delivered.read_bytes() == b"current translation"
    assert delivered_qml.read_bytes() == current_qml
    assert command.force == previous_force


def test_wheel_waits_for_cache_cleanup_before_enumerating_shared_catalogs(build_command, monkeypatch):
    command, source, output = build_command
    (source / "solin_en.ts").write_text('<TS version="2.1" language="en"/>', encoding="utf-8")
    cache = Path(command.get_finalized_command("build").build_base) / "translations" / "wheel"
    cache.mkdir(parents=True)
    work = cache / ".solin-translations-in-progress"
    work_created = Event()
    finish_work = Event()
    output_lock = compiler._output_lock

    def compile_in_parallel():
        with output_lock(cache):
            work.mkdir()
            try:
                work_created.set()
                assert finish_work.wait(timeout=10)
            finally:
                work.rmdir()

    @contextmanager
    def allow_cleanup_before_acquiring_lock(path):
        finish_work.set()
        with output_lock(path):
            yield

    iterdir = type(cache).iterdir
    with ThreadPoolExecutor(max_workers=1) as pool:
        owner = pool.submit(compile_in_parallel)
        assert work_created.wait(timeout=10)

        def enumerate_after_cleanup(path):
            if path == work:
                # Complete the other build between is_dir() and enumeration.
                finish_work.set()
                owner.result(timeout=10)
            return iterdir(path)

        monkeypatch.setattr(compiler, "_output_lock", allow_cleanup_before_acquiring_lock)
        monkeypatch.setattr(type(cache), "iterdir", enumerate_after_cleanup)
        try:
            command.run()
        finally:
            finish_work.set()
        owner.result(timeout=10)

    assert (output / "solin_en.qm").is_file()


def test_wheel_releases_cache_before_copying_payload_and_delivers_snapshot(build_command, monkeypatch):
    command, source, output = build_command
    (source / "solin_en.ts").write_text('<TS version="2.1" language="en"/>', encoding="utf-8")
    output_lock = compiler._output_lock
    catalog = None
    expected = None

    @contextmanager
    def prune_after_release(cache):
        nonlocal catalog, expected
        with output_lock(cache):
            yield
        # Another build can prune a locale as soon as the cache becomes available.
        with output_lock(cache):
            catalog = cache / "solin_en.qm"
            expected = catalog.read_bytes()
            catalog.unlink()

    copy_payload = build_py.run

    def copy_after_release(command):
        assert catalog is not None and not catalog.exists()
        copy_payload(command)

    monkeypatch.setattr(compiler, "_output_lock", prune_after_release)
    monkeypatch.setattr(build_py, "run", copy_after_release)
    command.run()

    assert (output / "solin_en.qm").read_bytes() == expected


@pytest.mark.parametrize(
    "linked_directory", ["wheel", "cache_parent", "cache_root", "cache_child", "cache_lock"],
)
def test_wheel_build_rejects_staging_links_before_copying(
    build_command, linked_directory,
):
    command, source, output = build_command
    staged_module = Path(command.build_lib) / "solin" / "__init__.py"
    staged_module.parent.mkdir(parents=True)
    staged_module.write_bytes(b"# previous wheel\n")
    staged_catalog = output / "solin_en.qm"
    if linked_directory != "wheel":
        output.mkdir(parents=True)
        staged_catalog.write_bytes(b"previous catalog")
    command.force = True
    cache = Path(command.get_finalized_command("build").build_base) / "translations" / "wheel"
    link = {
        "wheel": output,
        "cache_parent": cache.parent,
        "cache_root": cache,
        "cache_child": cache / "interrupted-build",
        "cache_lock": cache / ".solin-translations.lock",
    }[linked_directory]
    link.parent.mkdir(parents=True)
    if sys.platform == "win32":
        result = subprocess.run(
            ["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(source)],
            capture_output=True, check=False,
        )
        assert result.returncode == 0, result.stderr
        assert link.is_junction()
    else:
        link.symlink_to(source, target_is_directory=True)
    before = {path.relative_to(source): path.read_bytes() for path in source.rglob("*") if path.is_file()}

    expected_error = (
        compiler.TranslationCompilationError if linked_directory == "cache_lock" else OptionError
    )
    with pytest.raises(expected_error, match="link"):
        command.run()

    assert link.samefile(source)
    assert {path.relative_to(source): path.read_bytes() for path in source.rglob("*") if path.is_file()} == before
    assert staged_module.read_bytes() == b"# previous wheel\n"
    if linked_directory != "wheel":
        assert staged_catalog.read_bytes() == b"previous catalog"


@pytest.mark.parametrize("mode", ["editable_mode", "dry_run"])
def test_editable_and_dry_run_builds_never_invoke_the_compiler(build_command, monkeypatch, mode):
    command, _, output = build_command
    setattr(command, mode, True)

    def unexpected(*args, **kwargs):
        pytest.fail("Non-delivery builds must not prepare translation catalogs")

    monkeypatch.setattr(compiler, "prepared_catalogs", unexpected)
    command.run()
    assert not list(output.glob("*.qm"))


def test_wheel_build_propagates_compilation_failure(build_command, monkeypatch):
    command, _, _ = build_command
    staged_module = Path(command.build_lib) / "solin" / "__init__.py"
    staged_module.parent.mkdir(parents=True)
    staged_module.write_bytes(b"# previous wheel\n")

    def fail(source_dir: Path, output_dir: Path, *, validate_cache):
        raise compiler.TranslationCompilationError("invalid source catalog")

    monkeypatch.setattr(compiler, "prepared_catalogs", fail)
    with pytest.raises(compiler.TranslationCompilationError, match="invalid source catalog"):
        command.run()
    assert staged_module.read_bytes() == b"# previous wheel\n"
