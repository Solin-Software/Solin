"""Setuptools adapter for the Solin wheel payload."""

from contextlib import AbstractContextManager, nullcontext
from logging import INFO
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from typing import cast

from setuptools.command.bdist_wheel import bdist_wheel
from setuptools.command.build import build
from setuptools.command.build_py import build_py
from setuptools.command.egg_info import egg_info
from setuptools.errors import OptionError


WHEEL_CATALOG_CACHE = Path("translations", "wheel")


def _require_unlinked_staging_path(path: Path) -> None:
    if path.is_symlink() or path.is_junction():
        raise OptionError(f"The wheel staging tree contains a link: {path}")


def _verify_staging_tree(root: Path) -> None:
    pending = [root]
    while pending:
        path = pending.pop()
        _require_unlinked_staging_path(path)
        if path.is_dir():
            pending.extend(path.iterdir())


class BdistWheel(bdist_wheel):
    """Give each wheel its own payload until setuptools has archived it."""

    def finalize_options(self) -> None:
        self._explicit_bdist_dir = bool(self.bdist_dir)
        super().finalize_options()

    def run(self) -> None:
        if self.dry_run:
            super().run()
            return

        build_command = cast(build, self.get_finalized_command("build"))
        build_py_command = cast(BuildPy, self.get_finalized_command("build_py"))
        source_root = Path(build_py_command.get_package_dir("solin")).resolve()
        previous_bdist_dir = self.bdist_dir
        assert previous_bdist_dir is not None  # Set by bdist_wheel.finalize_options().
        staging_parent = Path(previous_bdist_dir)
        if not self._explicit_bdist_dir:
            staging_parent = staging_parent.parent
        staging_parent_root = staging_parent.resolve()
        if staging_parent_root.is_relative_to(source_root):
            raise OptionError("The wheel staging directories must be separate from the source package")
        catalog_root = Path(build_command.build_base).resolve() / WHEEL_CATALOG_CACHE
        if staging_parent_root.is_relative_to(catalog_root):
            raise OptionError("The wheel staging package must be separate from the translation cache")
        staging_parent.mkdir(parents=True, exist_ok=True)

        previous_build_lib = build_command.build_lib
        previous_build_run = self.distribution.have_run.get("build", False)
        with TemporaryDirectory(prefix="solin-wheel-", dir=staging_parent, delete=not self.keep_temp) as work:
            workspace = Path(work)
            self.bdist_dir = str(workspace / "wheel")
            metadata = cast(egg_info, self.reinitialize_command("egg_info"))
            metadata.egg_base = work
            if not self.skip_build:
                # install_lib reads build.build_lib after build_py has returned.
                build_command.build_lib = str(workspace / "lib")
                build_py_command = cast(BuildPy, self.reinitialize_command("build_py"))
                build_py_command.build_lib = build_command.build_lib
                build_py_command._isolated_payload = True
                self.distribution.have_run["build"] = False
            try:
                super().run()
            finally:
                if self.keep_temp:
                    self.announce(f"Retained wheel workspace at {workspace}", level=INFO)
                self.bdist_dir = previous_bdist_dir
                self.reinitialize_command("egg_info")
                if not self.skip_build:
                    build_command.build_lib = previous_build_lib
                    self.reinitialize_command("build_py")
                    self.distribution.have_run["build"] = previous_build_run


class BuildPy(build_py):
    """Compile current sources into the wheel's resource tree."""

    def initialize_options(self) -> None:
        super().initialize_options()
        self._isolated_payload = False
        self._translation_outputs: list[str] = []

    def run(self) -> None:
        if self.editable_mode or self.dry_run:
            return

        source_package = Path(self.get_package_dir("solin"))
        build_lib = Path(self.build_lib)
        output_package = build_lib / "solin"
        build_command = cast(build, self.get_finalized_command("build"))
        build_base = Path(build_command.build_base)
        staging_dir = build_base / WHEEL_CATALOG_CACHE

        source_root = source_package.resolve()
        output_root = build_lib.resolve() / "solin"
        catalog_root = build_base.resolve() / WHEEL_CATALOG_CACHE
        if (
            output_root.is_relative_to(source_root)
            or source_root.is_relative_to(output_root)
            or catalog_root.is_relative_to(source_root)
            or source_root.is_relative_to(catalog_root)
        ):
            raise OptionError("The wheel staging directories must be separate from the source package")
        if output_root.is_relative_to(catalog_root) or catalog_root.is_relative_to(output_root):
            raise OptionError("The wheel staging package must be separate from the translation cache")

        # Check the cache path before the compiler resolves it and opens its lock.
        _require_unlinked_staging_path(staging_dir.parent)
        _require_unlinked_staging_path(staging_dir)

        from solin.core.i18n.compiler import file_lock, prepared_catalogs

        source_dir = source_package / "resources" / "translations"
        output_dir = output_package / "resources" / "translations"

        payload_lock: AbstractContextManager[None] = nullcontext()
        if not self._isolated_payload:
            # Keep reusable builds serialized without blocking isolated wheels on payload I/O.
            lock_path = staging_dir.parent / ".solin-wheel-payload.lock"
            _require_unlinked_staging_path(lock_path)
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            payload_lock = file_lock(
                lock_path,
                on_timeout=lambda: OptionError(f"Timed out waiting for the wheel payload in {build_lib}"),
            )

        with payload_lock:
            # Setuptools may overwrite existing files through links during its first copy.
            _require_unlinked_staging_path(build_lib)
            _verify_staging_tree(output_package)

            with prepared_catalogs(
                source_dir, staging_dir, validate_cache=_verify_staging_tree,
            ) as catalogs:
                snapshots = {catalog.name: catalog.read_bytes() for catalog in catalogs}

            previous_force = self.force
            try:
                # Incremental build_py must deliver current bytes even after a checkout
                # or generation step leaves their timestamps older than the staging copy.
                self.force = True
                super().run()
                self.mkpath(str(output_dir))
                self._translation_outputs = []
                for name, contents in snapshots.items():
                    destination = output_dir / name
                    destination.write_bytes(contents)
                    self._translation_outputs.append(str(destination))
            finally:
                self.force = previous_force

            self._prune_package_outputs(output_package)

    def exclude_data_files(self, package, src_dir, files):
        files = super().exclude_data_files(package, src_dir, files)
        if package.startswith("solin."):
            # Namespace discovery can claim data declared relative to the Solin package.
            files = super().exclude_data_files("solin", self.get_package_dir("solin"), files)
        return files

    def _prune_package_outputs(self, output_package: Path) -> None:
        # install_lib copies the entire staging tree, including files build_py no longer lists.
        outputs = {Path(path) for path in self.get_outputs()}
        output_dirs = {parent for output in outputs for parent in output.parents}
        pending = [output_package]
        while pending:
            for path in pending.pop().iterdir():
                if path in outputs:
                    continue
                if path.is_junction():
                    path.rmdir()
                elif path.is_dir() and not path.is_symlink():
                    if path in output_dirs:
                        pending.append(path)
                    else:
                        shutil.rmtree(path)
                else:
                    path.unlink()

    def get_outputs(self, include_bytecode: bool = True) -> list[str]:
        return list(dict.fromkeys([
            *super().get_outputs(include_bytecode),
            *self._translation_outputs,
        ]))
