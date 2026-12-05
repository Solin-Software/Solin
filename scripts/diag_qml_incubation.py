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
PAGES = ("complete", "TimerView", "WifiReceiveView")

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

FORCE_READY = """
from PySide6.QtCore import QCoreApplication, QTimer
from PySide6.QtQml import QQmlComponent

def begin_with_ready_component(self):
    engine = self._widget.engine()
    mode = QQmlComponent.CompilationMode.PreferSynchronous
    if WARM_ASYNC:
        preloaded = QQmlComponent(engine, self._module_uri, self._type_name, mode, self)
        assert preloaded.isReady(), preloaded.errorString()
        mode = QQmlComponent.CompilationMode.Asynchronous
    for attempt in range(1, 25 if REQUIRE_IMMEDIATE_READY else 2):
        component = QQmlComponent(engine, self._module_uri, self._type_name, mode, self)
        if not REQUIRE_IMMEDIATE_READY or component.isReady():
            break
        component.deleteLater()
        QCoreApplication.processEvents()
    else:
        raise RuntimeError(f"Could not get immediately ready {self._type_name}")
    self._component = component
    component.statusChanged.connect(self._component_status_changed)
    status = component.status()
    print(f"initial {self._type_name} status={status.name} attempt={attempt}", file=sys.stderr, flush=True)
    if DEFER_INITIAL:
        QTimer.singleShot(0, self, lambda: self._component_status_changed(component.status()))
    else:
        self._component_status_changed(status)

QmlLoadHandle._begin_asynchronous_load = begin_with_ready_component
"""



EARLY_READINESS = """
from time import monotonic, sleep
from PySide6.QtCore import QCoreApplication
from PySide6.QtQml import QQmlComponent

def begin_at_status_boundary(self):
    engine = self._widget.engine()
    preloaded = QQmlComponent(
        engine, self._module_uri, self._type_name, QQmlComponent.CompilationMode.PreferSynchronous, self,
    )
    assert preloaded.isReady(), preloaded.errorString()
    component = QQmlComponent(
        engine, self._module_uri, self._type_name, QQmlComponent.CompilationMode.Asynchronous, self,
    )
    self._component = component
    # Let the Qt loader thread advance without dispatching the GUI-thread completion event.
    deadline = monotonic() + 1
    while component.isLoading() and monotonic() < deadline:
        sleep(0.001)
    status = component.status()
    print(f"before GUI completion {self._type_name} status={status.name} "
          f"url={component.url().toString()!r} progress={component.progress()}", file=sys.stderr, flush=True)
    if not component.isReady() or not component.url().isEmpty():
        raise RuntimeError(f"Did not observe readiness before the URL resolves for {self._type_name}")
    if WAIT_FOR_URL:
        deadline = monotonic() + 1
        while (component.url().isEmpty() or not component.isReady()) and not component.isError():
            if monotonic() >= deadline:
                raise RuntimeError(f"Qt did not resolve the QML URL for {self._type_name}")
            QCoreApplication.processEvents()
            sleep(0.001)
        print(f"after GUI completion {self._type_name} status={component.status().name} "
              f"url={component.url().toString()!r}", file=sys.stderr, flush=True)
    component.statusChanged.connect(self._component_status_changed)
    self._component_status_changed(component.status())

QmlLoadHandle._begin_asynchronous_load = begin_at_status_boundary
"""



STOP_AFTER_TOOLBAR = """
from solin.bootstrap import qml_runtime_verification as verification

qualify_load = verification._qualify_load

def qualify_toolbar(handle, module, name, *, deadline):
    widget = qualify_load(handle, module, name, deadline=deadline)
    if name != "QuickAccessToolbar" or widget.rootObject() is None:
        raise RuntimeError(f"Expected a created toolbar, got {module}.{name}")
    raise RuntimeError("Diagnostic toolbar creation completed")

verification._qualify_load = qualify_toolbar
"""


def prepare(root: Path, page: str) -> Path:
    source = shutil.copytree(REPO / "src/solin/qml", root / "input")
    if page != "complete":
        component = source / "Solin" / f"{page}.qml"
        qml = component.read_text(encoding="utf-8")
        marker = "Rectangle {"
        assert marker in qml
        component.write_text(qml.replace(marker, marker + "\n    required property string smokeRequired", 1),
                             encoding="utf-8")
    build_qml_archive(source, root / "qml/solin-qml.rcc")
    return root / "ui/qml/loader.py"


def observe(loader: Path, page: str, *, setup: str, timeout: float, native_trace: bool = False) -> tuple[str, str]:
    environment = os.environ.copy()
    command = [sys.executable, "-B", "-c", setup + _RUN_QML_RUNTIME, str(loader)]
    if native_trace:
        script = loader.parents[2] / "diagnose.py"
        script.write_text(setup + _RUN_QML_RUNTIME, encoding="utf-8")
        environment["PYTHONPATH"] = str(REPO / "src")
        command = [
            "lldb", "--batch", "--no-lldbinit",
            "-o", "settings set target.process.stop-on-exec false", "-o", "run", "-k", "thread backtrace", "--", sys.executable, "-B", str(script), str(loader),
        ]
    try:
        run = subprocess.run(
            command,
            cwd=REPO / "src", env=environment, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=timeout, check=False,
        )
    except subprocess.TimeoutExpired as exc:
        stderr = exc.stderr or b""
        stderr = stderr.decode("utf-8", errors="replace") if isinstance(stderr, bytes) else stderr
        outcome = "segfault-then-timeout" if "Segmentation fault" in stderr else "timeout"
        return outcome, stderr
    if native_trace:
        return "debugger-crash" if "stop reason = EXC_BAD_ACCESS" in run.stdout else "debugger", (
            run.stdout + run.stderr
        )
    if run.returncode == 0 and page == "complete":
        try:
            if json.loads(run.stdout)["ok"] is True:
                return "controlled", run.stderr
        except (ValueError, KeyError, TypeError):
            pass
    expected_toolbar_exit = "Diagnostic toolbar creation completed" in run.stderr and STOP_AFTER_TOOLBAR in setup
    expected_page_error = page in run.stderr and "smokeRequired" in run.stderr
    if run.returncode == 1 and (expected_toolbar_exit or expected_page_error):
        try:
            if json.loads(run.stdout)["ok"] is False:
                return "controlled", run.stderr
        except (ValueError, KeyError, TypeError):
            pass
    if "Segmentation fault" in run.stderr or "Windows fatal exception: access violation" in run.stderr:
        return "native-crash", run.stderr
    return f"unexpected({run.returncode})", run.stderr + run.stdout


def main() -> None:
    parser = argparse.ArgumentParser(description="Repeat the exact packaged QML failure fixtures in fresh processes")
    parser.add_argument("--repeats", type=int, default=12)
    parser.add_argument("--mode", choices=("baseline", "ready", "ready-deferred", "warm-async", "gated", "gated-deferred", "lldb",
                                         "early-ready", "resolved-url"), default="baseline")
    parser.add_argument("--page", action="append", choices=PAGES)
    parser.add_argument("--timeout", type=float, default=15)
    parser.add_argument("--expect", choices=("native-crash", "controlled"))
    parser.add_argument("--stop-after-toolbar", action="store_true")
    args = parser.parse_args()
    counts: Counter[tuple[str, str]] = Counter()
    with TemporaryDirectory(prefix="diag-qml-incubation-") as directory:
        loaders = {page: prepare(Path(directory) / page, page) for page in (args.page or PAGES)}
        for trial in range(args.repeats):
            for page, loader in loaders.items():
                if args.mode == "baseline":
                    setup = TRACE_LOADER if trial % 2 else ""
                elif args.mode in {"early-ready", "resolved-url"}:
                    setup = TRACE_LOADER + f"\nWAIT_FOR_URL = {args.mode == 'resolved-url'}\n" + EARLY_READINESS
                else:
                    setup = (
                        TRACE_LOADER
                        + f"\nDEFER_INITIAL = {args.mode in {'ready-deferred', 'gated-deferred'}}\n"
                        + f"\nWARM_ASYNC = {args.mode in {'warm-async', 'gated', 'gated-deferred', 'lldb'}}\n"
                        + f"\nREQUIRE_IMMEDIATE_READY = {args.mode in {'gated', 'gated-deferred', 'lldb'}}\n"
                        + FORCE_READY
                    )
                if args.stop_after_toolbar:
                    setup += STOP_AFTER_TOOLBAR
                status, stderr = observe(
                    loader, page, setup=setup, timeout=args.timeout, native_trace=args.mode == "lldb",
                )
                counts[page, status] += 1
                print(f"trial={trial+1} page={page} mode={args.mode} outcome={status}", flush=True)
                if status != "controlled" or trial == 1:
                    print(stderr[-7800:], flush=True)
    print(f"SUMMARY platform={os.environ.get('QT_QPA_PLATFORM')} mode={args.mode} outcomes={dict(counts)}",
          flush=True)
    if args.expect and any(outcome != args.expect for _, outcome in counts):
        raise SystemExit(f"Expected every trial to return {args.expect}")


if __name__ == "__main__":
    main()
