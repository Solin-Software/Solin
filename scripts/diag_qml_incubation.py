from __future__ import annotations

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from scripts.package_qml_runtime import build_qml_archive
from tests.contract.test_package_qml_runtime import _RUN_QML_RUNTIME

REPO = Path(__file__).resolve().parents[1]
PAGES = ("TimerView", "WifiReceiveView")

TRACE_LOADER = """
from solin.ui.qml.loader import QmlLoadHandle

component_changed = QmlLoadHandle._component_status_changed
incubator_changed = QmlLoadHandle._incubator_status_changed

def trace_component(self, status):
    print(f"component enter {self._type_name} {status.name}", file=sys.stderr, flush=True)
    component_changed(self, status)
    print(f"component exit {self._type_name} {status.name}", file=sys.stderr, flush=True)

def trace_incubator(self, status):
    print(f"incubator enter {self._type_name} {status.name}", file=sys.stderr, flush=True)
    incubator_changed(self, status)
    print(f"incubator exit {self._type_name} {status.name}", file=sys.stderr, flush=True)

import sys
QmlLoadHandle._component_status_changed = trace_component
QmlLoadHandle._incubator_status_changed = trace_incubator
"""


def prepare(root: Path, page: str) -> Path:
    source = shutil.copytree(REPO / "src/solin/qml", root / "input")
    component = source / "Solin" / f"{page}.qml"
    qml = component.read_text(encoding="utf-8")
    marker = "Rectangle {"
    assert marker in qml
    component.write_text(qml.replace(marker, marker + "\n    required property string smokeRequired", 1),
                         encoding="utf-8")
    build_qml_archive(source, root / "qml/solin-qml.rcc")
    return root / "ui/qml/loader.py"


def observe(loader: Path, page: str, *, trace: bool) -> tuple[str, str]:
    try:
        run = subprocess.run(
            [sys.executable, "-B", "-c", (TRACE_LOADER if trace else "") + _RUN_QML_RUNTIME, str(loader)],
            cwd=REPO / "src", capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=24, check=False,
        )
    except subprocess.TimeoutExpired as exc:
        stderr = exc.stderr or b""
        stderr = stderr.decode("utf-8", errors="replace") if isinstance(stderr, bytes) else stderr
        outcome = "segfault-then-timeout" if "Segmentation fault" in stderr else "timeout"
        return outcome, stderr
    if run.returncode == 1 and page in run.stderr and "smokeRequired" in run.stderr:
        try:
            if json.loads(run.stdout)["ok"] is False:
                return "controlled", run.stderr
        except (ValueError, KeyError, TypeError):
            pass
    if "Segmentation fault" in run.stderr:
        return "segfault", run.stderr
    return f"unexpected({run.returncode})", run.stderr + run.stdout


def main() -> None:
    parser = argparse.ArgumentParser(description="Repeat the exact packaged QML failure fixtures in fresh processes")
    parser.add_argument("--repeats", type=int, default=12)
    args = parser.parse_args()
    counts: Counter[tuple[str, str]] = Counter()
    with TemporaryDirectory(prefix="diag-qml-incubation-") as directory:
        loaders = {page: prepare(Path(directory) / page, page) for page in PAGES}
        for trial in range(args.repeats):
            for page, loader in loaders.items():
                status, stderr = observe(loader, page, trace=bool(trial % 2))
                counts[page, status] += 1
                print(f"trial={trial+1} page={page} trace={bool(trial % 2)} outcome={status}", flush=True)
                if status != "controlled" or trial == 1:
                    print(stderr[-6000:], flush=True)
    print(f"SUMMARY platform={os.environ.get('QT_QPA_PLATFORM')} outcomes={dict(counts)}", flush=True)


if __name__ == "__main__":
    main()
