"""Setuptools adapter for the Solin wheel payload."""

from pathlib import Path
import shutil

from setuptools.command.build_py import build_py
from setuptools.errors import OptionError


class BuildPy(build_py):
    """Compile current sources into the wheel's resource tree."""

    def run(self) -> None:
        if self.editable_mode or self.dry_run:
            return

        source_package = Path(self.get_package_dir("solin"))
        build_lib = Path(self.build_lib)
        output_package = build_lib / "solin"
        source_root = source_package.resolve()
        output_root = output_package.resolve()
        if (
            output_root != build_lib.resolve() / "solin"
            or output_root.is_relative_to(source_root)
            or source_root.is_relative_to(output_root)
        ):
            raise OptionError("The wheel staging package must be separate from the source package")

        super().run()

        from solin.core.i18n.compiler import compile_catalogs

        source_dir = source_package / "resources" / "translations"
        build_base = Path(self.get_finalized_command("build").build_base)
        staging_dir = build_base / "translations" / "wheel"
        catalogs = compile_catalogs(source_dir, staging_dir)
        output_dir = output_package / "resources" / "translations"
        self.mkpath(str(output_dir))
        self._translation_outputs = []
        previous_force = self.force
        try:
            # A newer delivery timestamp must never override fingerprinted sources.
            self.force = True
            for catalog in catalogs:
                destination = output_dir / catalog.name
                self.copy_file(str(catalog), str(destination))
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
            *getattr(self, "_translation_outputs", ()),
        ]))
