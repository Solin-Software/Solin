"""Compile Qt catalogs without importing the application."""

import re
import shutil
import subprocess
import sysconfig
import xml.etree.ElementTree as ET
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
CATALOGS = ROOT / "src/solin/ui/i18n"


def qt(tool: str, *args: str | Path) -> None:
    scripts = sysconfig.get_path("scripts")
    executable = shutil.which(f"pyside6-{tool}", path=scripts)
    if executable is None:
        raise SystemExit(f"Missing pyside6-{tool} in the active Python environment")
    subprocess.run([executable, *args], cwd=ROOT, check=True)


def check_placeholders(ts: Path) -> None:
    """Qt 6.12 can accept changed argument indexes even with -fail-on-invalid.

    Named markers such as {name} are filled in by web pages and are unknown to Qt.
    """
    marker = re.compile(r"%L?(n|[1-9][0-9]?)|(\{\w+\})")
    for context in ET.parse(ts).iter("context"):
        for message in context.findall("message"):
            translation = message.find("translation")
            if translation is None or translation.get("type") == "unfinished":
                continue
            source = message.findtext("source", "")
            expected = set(marker.findall(source))
            for form in translation.findall("numerusform") or [translation]:
                if set(marker.findall(form.text or "")) != expected:
                    raise SystemExit(
                        f"Invalid placeholders in {ts.name} [{context.findtext('name')}] {source}"
                    )


def _compile(ts: Path, output: Path, drafts: bool) -> Path:
    check_placeholders(ts)
    target = output / f"{ts.stem}.qm"
    qt(
        "lrelease",
        "-nounfinished" if drafts else "-fail-on-unfinished",
        "-fail-on-invalid",
        ts.resolve(),
        "-qm",
        target.resolve(),
    )
    return target


def compile_sources(sources: Iterable[Path], output: Path, *, drafts: bool = False) -> list[Path]:
    """Drafts omit unfinished messages, which then fall back to English. Releases reject them."""
    with ThreadPoolExecutor(max_workers=4) as pool:
        return list(pool.map(lambda ts: _compile(ts, output, drafts), sources))


def compile_catalogs(source: Path, output: Path, *, drafts: bool = False) -> list[Path]:
    """Replace changed catalogs only after every source compiles."""
    sources = sorted(source.glob("*.ts"))
    if not sources:
        raise SystemExit(f"No translation sources in {source}")
    output.mkdir(parents=True, exist_ok=True)
    targets = []
    with TemporaryDirectory(dir=output) as directory:
        for compiled in compile_sources(sources, Path(directory), drafts=drafts):
            target = output / compiled.name
            if not target.is_file() or target.read_bytes() != compiled.read_bytes():
                compiled.replace(target)
            targets.append(target)
    return targets
