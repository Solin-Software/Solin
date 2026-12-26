"""Let Solin stage its own QML plugins and their dependency closure."""

import os
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    # Nuitka is build-only and its untyped default hook returns an empty tuple.
    class NuitkaPluginBase:
        def removeDllDependencies(
            self, dll_filename: str, dll_filenames: tuple[str, ...]
        ) -> tuple[str, ...]: ...
else:
    from nuitka.plugins.PluginBase import NuitkaPluginBase


class SolinQmlPlugin(NuitkaPluginBase):
    plugin_name = "solin-qml"
    _imports = Path(os.environ["SOLIN_QML_IMPORTS"]).resolve()

    def removeDllDependencies(self, dll_filename: str, dll_filenames: tuple[str, ...]) -> tuple[str, ...]:
        # Nuitka 4.4 scans dependencies even for DLLs excluded by --noinclude-dlls.
        # Ignore only edges originating in the discarded QML tree. Shared dependencies
        # from Python extensions and platform plugins remain discoverable.
        return dll_filenames if Path(dll_filename).resolve().is_relative_to(self._imports) else ()
