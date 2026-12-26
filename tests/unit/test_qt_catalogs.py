"""Translation contracts that must hold independently of the translated wording."""

import subprocess
from pathlib import Path

import pytest

import solin
from tools.translations import CATALOGS, check_placeholders, compile_catalogs


def test_generated_catalogs_are_current_and_packaged(tmp_path: Path) -> None:
    packaged = Path(solin.__file__).parent / "ui/i18n"
    compiled = compile_catalogs(CATALOGS, tmp_path)
    assert {path.name for path in packaged.glob("*.qm")} == {path.name for path in compiled}
    for path in compiled:
        installed = packaged / path.name
        assert installed.read_bytes() == path.read_bytes(), (
            f"Regenerate {path.name} with python -m tools.resources"
        )


def test_only_development_builds_accept_drafts(tmp_path: Path) -> None:
    catalog(tmp_path, "Ready", "Pronto")
    output = tmp_path / "compiled"
    (target,) = compile_catalogs(tmp_path, output)
    previous = target.read_bytes()
    ts = catalog(tmp_path, "Ready", "Rascunho")
    ts.write_text(
        ts.read_text(encoding="utf-8").replace("<translation>", '<translation type="unfinished">'),
        encoding="utf-8",
    )
    with pytest.raises(subprocess.CalledProcessError):
        compile_catalogs(tmp_path, output)
    assert target.read_bytes() == previous
    assert list(output.iterdir()) == [target]
    compile_catalogs(tmp_path, output, drafts=True)
    assert target.read_bytes() != previous


@pytest.mark.parametrize(
    ("source", "translation"),
    [
        ("%1 to %2", "%2 from %1"),
        ("Count: %1", "%L1"),
        ("{sent} of {total}", "{total}: {sent}"),
        ("%n items", "<numerusform>%n item</numerusform><numerusform>%n items</numerusform>"),
    ],
)
def test_placeholders_allow_reordering_and_localized_numbers(tmp_path: Path, source: str, translation: str):
    check_placeholders(catalog(tmp_path, source, translation))


@pytest.mark.parametrize(
    ("source", "translation"),
    [
        ("%1", "%2"),
        ("%10", "%1"),
        ("%1", "%1 %2"),
        ("Sending {percent}", "{porcento}"),
        ("%n · %1", "<numerusform>%n</numerusform><numerusform>%n · %1</numerusform>"),
        ("%n", "<numerusform>%n</numerusform><numerusform>items</numerusform>"),
    ],
)
def test_missing_or_unknown_arguments_fail_even_in_one_form(tmp_path: Path, source: str, translation: str):
    with pytest.raises(SystemExit, match="placeholders"):
        check_placeholders(catalog(tmp_path, source, translation))


def catalog(tmp_path: Path, source: str, translation: str) -> Path:
    ts = tmp_path / "example.ts"
    plural = ' numerus="yes"' if "%n" in source else ""
    ts.write_text(
        f"<TS><context><name>Example</name><message{plural}><source>{source}</source>"
        f"<translation>{translation}</translation></message></context></TS>",
        encoding="utf-8",
    )
    return ts
