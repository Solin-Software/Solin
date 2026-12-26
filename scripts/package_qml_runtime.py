"""Stage the desktop's Qt Quick modules and their native dependencies from the active PySide wheel."""

import re
import shutil
import sys
from pathlib import Path

from PySide6.QtCore import QLibraryInfo

from tools.native import linux

from ._windows_pe import pe_imports
from .finalize_macos_bundle import framework_links

# FluentWinUI3 inherits Fusion, then Basic. File dialogs use FolderListModel
# when the platform cannot supply a native picker.
MODULES = (
    "Qt/labs/folderlistmodel",
    "QtCore",
    "QtQml",
    "QtQml/Models",
    "QtQml/WorkerScript",
    "QtQuick",
    "QtQuick/Controls",
    "QtQuick/Controls/impl",
    "QtQuick/Controls/Basic",
    "QtQuick/Controls/Basic/impl",
    "QtQuick/Controls/Fusion",
    "QtQuick/Controls/Fusion/impl",
    "QtQuick/Controls/FluentWinUI3",
    "QtQuick/Controls/FluentWinUI3/impl",
    "QtQuick/Dialogs",
    "QtQuick/Dialogs/quickimpl",
    "QtQuick/Effects",
    "QtQuick/Layouts",
    "QtQuick/Shapes",
    "QtQuick/Templates",
    "QtQuick/Window",
)


def _exclude_submodules(directory: str, names: list[str]) -> set[str]:
    # Keep nested images, selectors and dialog components, but select each module explicitly.
    return {name for name in names if name == "designer" or (Path(directory) / name / "qmldir").is_file()}


def imports_path() -> Path:
    return Path(QLibraryInfo.path(QLibraryInfo.LibraryPath.QmlImportsPath))


def verify_runtime(dist: Path) -> None:
    """SideView uses the system browser. Qt WebEngine belongs only in browser tests."""
    for path in dist.iterdir():
        if re.match(r"^(?:lib)?Qt6?WebEngine", path.name, re.IGNORECASE):
            raise RuntimeError(f"Unexpected Qt WebEngine dependency in the application: {path.name}")


def stage_modules(output: Path) -> list[Path]:
    source = imports_path()
    plugins = []
    for name in MODULES:
        target = output / name
        shutil.copytree(source / name, target, ignore=_exclude_submodules)
        metadata = (target / "qmldir").read_text(encoding="utf-8")
        for plugin in re.findall(r"^(?:optional )?plugin\s+(\S+)", metadata, re.MULTILINE):
            binary = next(
                (p for p in target.glob(f"*{plugin}.*") if p.suffix in {".dll", ".so", ".dylib"}),
                None,
            )
            if binary is None:
                raise RuntimeError(f"Missing QML plugin {plugin} for {name}")
            plugins.append(binary)
    return plugins


def _dependencies(binary: Path) -> set[str]:
    if sys.platform == "win32":
        return {name for name in pe_imports(binary) if name.lower().startswith("qt6")}
    if sys.platform == "darwin":
        return set(framework_links(binary).values())
    return {name for name in linux.needed_libraries(binary) if name.startswith("libQt6")}


def stage_libraries(output: Path, plugins: list[Path], dist: Path) -> None:
    """Follow plugin imports transitively, preserving libraries already relocated by Nuitka."""
    kind = QLibraryInfo.LibraryPath
    source = Path(QLibraryInfo.path(kind.PrefixPath if sys.platform == "win32" else kind.LibrariesPath))
    pending = list(plugins)
    seen = set()
    if sys.platform == "win32" and not (dist / "opengl32sw.dll").is_file():
        shutil.copy2(source / "opengl32sw.dll", output)
    while pending:
        for name in _dependencies(pending.pop()) - seen:
            seen.add(name)
            if Path(name).name != name:
                raise RuntimeError(f"Unexpected Qt library name: {name}")
            library = source / name
            if sys.platform == "darwin":
                # The bundle normalizer rewrites framework references to these flat binaries.
                library = source / f"{name}.framework" / "Versions/A" / name
            if not (dist / name).is_file():
                shutil.copy2(library, output / name)
            pending.append(library)
