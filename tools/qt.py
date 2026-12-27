"""Check the Qt source tree or regenerate its tracked artifacts."""

import argparse
import shutil
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import QLibraryInfo

from solin.core.languages import LANGUAGES, SOURCE_LANGUAGE

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.translations import CATALOGS, ROOT, compile_catalogs, compile_sources, qt

APP = ROOT / "src/solin"
UI = APP / "ui"


def extract(targets: list[Path], *options: str) -> None:
    """Refresh TS files in one pass. Qt derives the locale of a new file from its name."""
    qt(
        "lupdate",
        "-warnings-are-errors",
        "-extensions",
        "qml,py",
        UI,
        APP / "features/timer",
        APP / "features/compositions",
        APP / "features/bible/projection",
        APP / "features/remote",
        APP / "features/room",
        APP / "features/scenes",
        APP / "features/receive",
        ROOT / "tools/qt_messages.py",
        "-no-obsolete",
        "-locations",
        "none",
        "-source-language",
        SOURCE_LANGUAGE,
        *options,
        "-ts",
        *targets,
    )


def generate_catalogs(temp: Path, update: bool) -> list[Path]:
    catalogs = {code: CATALOGS / f"{language.catalog}.ts" for code, language in LANGUAGES.items()}
    generated = {code: temp / catalog.name for code, catalog in catalogs.items()}
    for code, catalog in catalogs.items():
        if catalog.exists():
            shutil.copyfile(catalog, generated[code])
    extract([generated[SOURCE_LANGUAGE]], "-pluralonly")
    extract([ts for code, ts in generated.items() if code != SOURCE_LANGUAGE])
    for code, ts in generated.items():
        declared = ET.parse(ts).getroot().get("language")
        if declared != code:
            raise SystemExit(f"{ts.name} declares {declared} instead of {code}")
    compile_sources(generated.values(), temp, drafts=update)
    return list(catalogs.values())


def generate(temp: Path, update: bool) -> None:
    targets = generate_catalogs(temp, update)
    metatypes = Path(QLibraryInfo.path(QLibraryInfo.LibraryPath.PrefixPath)) / "metatypes"
    for module, name, source in (
        ("I18n", "languages", "languages.py"),
        ("Window", "frame", "platform/window_frame/__init__.py"),
        ("Media", "provider", "core/media/assets/provider.py"),
    ):
        types = UI / "Solin" / module / f"{name}.qmltypes"
        meta = temp / f"{name}.json"
        qt("metaobjectdump", "--suppress-file", "-o", meta, APP / source)
        qt(
            "qmltyperegistrar",
            f"--foreign-types={metatypes / 'qt6qml_metatypes.json'}",
            "--import-name",
            f"Solin.{module}",
            "--major-version",
            "1",
            "-o",
            temp / f"{name}.cpp",
            "--generate-qmltypes",
            temp / types.name,
            meta,
        )
        targets.append(types)
    for target in targets:
        generated = temp / target.name
        if target.is_file() and target.read_text(encoding="utf-8") == generated.read_text(encoding="utf-8"):
            continue
        if not update:
            raise SystemExit(f"Missing or stale {target.name}. Run python tools/qt.py --update")
        shutil.copyfile(generated, target)
    if update:
        compile_catalogs(CATALOGS, CATALOGS, drafts=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--update", action="store_true", help="Refresh TS, QM and QML type metadata")
    args = parser.parse_args()
    # Qt silently replaces invalid UTF-8 in QML string literals.
    sources = sorted(UI.rglob("*.qml"))
    for source in sources:
        try:
            source.read_text(encoding="utf-8")
        except UnicodeDecodeError as error:
            raise SystemExit(f"Invalid UTF-8 in {source.relative_to(ROOT)} at byte {error.start}") from error
    with TemporaryDirectory() as folder:
        generate(Path(folder), args.update)
    modules = [arg for name in ("design", "meetings", "playback") for arg in ("-i", UI / name / "qmldir")]
    qt("qmllint", "-I", UI, "-I", ROOT / "tools/qml", *modules, *sources)


if __name__ == "__main__":
    main()
