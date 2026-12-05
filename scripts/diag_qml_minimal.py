from __future__ import annotations

import argparse
from collections import Counter
import os
import subprocess
import sys

from PySide6.QtCore import QUrl
from PySide6.QtQml import QQmlComponent, QQmlIncubationController, QQmlIncubator
from PySide6.QtQuickWidgets import QQuickWidget
from PySide6.QtWidgets import QApplication


def run_child(controller_mode: str, shape: str, callback: str, repeats: int) -> None:
    app = QApplication([])
    widget = QQuickWidget()
    engine = widget.engine()
    controller = QQmlIncubationController() if controller_mode == "manual" else None
    engine.setIncubationController(controller)
    base = "import QtQuick\n"
    children = ""
    if shape == "controls":
        base += "import QtQuick.Controls\n"
        children = "Button { text: 'test' } Popup { Item {} }"
    qml = f"{base}Rectangle {{ required property string smokeRequired; {children} }}"
    component = QQmlComponent(engine)
    component.setData(qml.encode(), QUrl("qrc:/Minimal.qml"))
    assert component.isReady(), component.errorString()
    entered_error = 0

    class Incubator(QQmlIncubator):
        def statusChanged(self, status):
            nonlocal entered_error
            if status == self.Status.Error:
                entered_error += 1
                assert any("smokeRequired" in error.description() for error in self.errors())

    for repeat in range(repeats):
        cls = Incubator if callback == "python" else QQmlIncubator
        incubator = cls(QQmlIncubator.IncubationMode.Asynchronous)
        component.create(incubator, widget.rootContext())
        if controller is not None:
            if repeat == 0:
                assert incubator.isLoading()
            controller.incubateFor(50)
        assert incubator.isError(), incubator.status()
        assert any("smokeRequired" in error.description() for error in incubator.errors())
        app.processEvents()
    if callback == "python":
        assert entered_error == repeats, entered_error
    engine.setIncubationController(None)


def run_parent(repeats: int) -> None:
    counts: Counter[str] = Counter()
    for controller in ("none", "manual"):
        for shape in ("rectangle", "controls"):
            for callback in ("plain", "python"):
                command = [
                    sys.executable, "-X", "faulthandler", "-m", "scripts.diag_qml_minimal",
                    "--child", controller, shape, callback, "--repeats", str(repeats),
                ]
                label = f"controller={controller} shape={shape} callback={callback}"
                try:
                    result = subprocess.run(command, check=False, capture_output=True, text=True, timeout=25)
                except subprocess.TimeoutExpired as error:
                    print(f"{label} timeout {error.stderr!r}", flush=True)
                    counts["timeout"] += 1
                    continue
                status = {0: "controlled", -11: "segfault"}.get(result.returncode, f"exit{result.returncode}")
                counts[status] += 1
                print(f"{label} outcome={status} repeats={repeats}", flush=True)
                if result.returncode:
                    print(result.stderr, flush=True)
    print(f"MINIMAL SUMMARY platform={os.environ.get('QT_QPA_PLATFORM')} outcomes={dict(counts)}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Isolate the Qt incubation error from the packaged views")
    parser.add_argument("--child", nargs=3)
    parser.add_argument("--repeats", type=int, default=250)
    args = parser.parse_args()
    if args.child:
        run_child(*args.child, args.repeats)
    else:
        run_parent(args.repeats)


if __name__ == "__main__":
    main()
