"""Configure local Qt Quick imports for source and packaged hosts."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QResource
from PySide6.QtQml import QQmlEngine

_ARCHIVE_NAME = "solin-qml.rcc"
_RESOURCE_ROOT = ":/qt/qml"
_registered_archives: set[Path] = set()


def _register_archive(archive: Path, module_files: dict[str, str]) -> None:
    archive = archive.resolve()
    already_registered = archive in _registered_archives
    if not already_registered and not QResource.registerResource(str(archive)):
        raise RuntimeError(f"Could not register Solin QML resource archive: {archive}")
    for uri, file in module_files.items():
        if not QResource(f"{_RESOURCE_ROOT}/{file}").isValid():
            # Another engine may already depend on a successfully loaded archive.
            if not already_registered:
                QResource.unregisterResource(str(archive))
            raise RuntimeError(f"Missing QML module {uri} in resource archive: {archive}")
    _registered_archives.add(archive)


def configure_qml_import_root(
    engine: QQmlEngine, qml_root: Path, *required_modules: str,
) -> None:
    module_files = {
        uri: f"{uri.replace('.', '/')}/qmldir" for uri in required_modules
    }
    source_modules = {uri for uri, file in module_files.items() if (qml_root / file).is_file()}
    archive = qml_root / _ARCHIVE_NAME
    if archive.exists():
        if source_modules:
            raise RuntimeError(f"Both QML sources and a resource archive exist in: {qml_root}")
        _register_archive(archive, module_files)
        import_root = f"qrc{_RESOURCE_ROOT}"
    else:
        if not source_modules:
            raise RuntimeError(f"No Solin QML module sources or resource archive in: {qml_root}")
        for uri in module_files:
            if uri not in source_modules:
                raise RuntimeError(f"Missing QML module {uri} in source tree: {qml_root}")
        import_root = qml_root.as_posix()

    # Give the selected deployment priority over ambient QML import paths.
    if engine.importPathList()[:1] != [import_root]:
        engine.addImportPath(import_root)
