"""The desktop log must remain useful without retaining user content."""

import logging
import subprocess
import sys
import threading
from enum import StrEnum
from pathlib import Path
from typing import Any
from unittest.mock import patch

from PySide6.QtCore import QUrl
from PySide6.QtQml import QQmlError

from solin.core.diagnostics import report
from solin.diagnostics import desktop_log
from solin.version import VERSION


def test_uncaught_exceptions_reach_disk_and_keep_default_reporting(tmp_path: Path):
    # Real interpreter hooks and Qt callbacks must not replace the test runner's hooks.
    program = """
import sys
from pathlib import Path
from threading import Thread
from PySide6.QtCore import QCoreApplication, QTimer
from solin.diagnostics import desktop_log

def worker():
    raise ValueError("private-worker")

def callback():
    try:
        raise RuntimeError("private-callback")
    finally:
        app.quit()

def fail():
    raise OSError("C:/Users/private-person/Desktop/private-video.mp4")

app = QCoreApplication([])
with desktop_log(Path(sys.argv[1])):
    thread = Thread(target=worker, name="private-thread")
    thread.start()
    thread.join()
    QTimer.singleShot(0, callback)
    app.exec()
    fail()
"""
    result = subprocess.run(
        [sys.executable, "-c", program, str(tmp_path)], capture_output=True, timeout=20, check=False
    )
    assert result.returncode != 0
    text = (tmp_path / "logs/solin.log").read_text(encoding="utf-8")
    for exception, function in (("ValueError", "worker"), ("RuntimeError", "callback"), ("OSError", "fail")):
        assert exception.encode() in result.stderr
        assert text.count(exception) == 1
        assert f"__main__.{function}:" in text
    assert "private-" not in text and "Users" not in text and str(tmp_path) not in text


def test_exception_hooks_are_scoped_and_ignore_normal_exits(tmp_path: Path):
    previous = sys.excepthook, threading.excepthook
    try:
        with desktop_log(tmp_path):
            raise SystemExit(3)
    except SystemExit as exc:
        assert exc.code == 3
    else:
        raise AssertionError("SystemExit was swallowed")
    assert previous == (sys.excepthook, threading.excepthook)
    assert "SystemExit" not in (tmp_path / "logs/solin.log").read_text(encoding="utf-8")


def test_stalled_writer_cannot_block_interpreter_shutdown(tmp_path: Path):
    # Exercise interpreter shutdown too. logging.shutdown() also closes registered handlers.
    program = """
import logging
import sys
from pathlib import Path
from threading import Event
from solin.diagnostics import desktop_log

entered = Event()
original = logging.Formatter.format
def stall(self, record):
    if record.name == "desktop":
        entered.set()
        Event().wait()
    return original(self, record)

logging.Formatter.format = stall
with desktop_log(Path(sys.argv[1])):
    assert entered.wait(5)
"""
    subprocess.run([sys.executable, "-c", program, str(tmp_path)], timeout=10, check=True)


def test_warning_storm_preserves_capacity_for_fatal_events(tmp_path: Path):
    entered = threading.Event()
    resume = threading.Event()
    original = logging.Formatter.format

    def delayed_write(formatter: logging.Formatter, record: logging.LogRecord) -> str:
        entered.set()
        resume.wait(10)
        return original(formatter, record)

    with patch.object(logging.Formatter, "format", delayed_write), patch.object(sys, "excepthook") as prior:
        with desktop_log(tmp_path) as log:
            try:
                assert log and entered.wait(5)
                for _ in range(1200):
                    log.qml_warnings([QQmlError()])
                sys.excepthook(ArithmeticError, ArithmeticError("private-error"), None)
                prior.assert_called_once()
            finally:
                resume.set()
        assert sys.excepthook is prior
    text = (tmp_path / "logs/solin.log").read_text(encoding="utf-8")
    assert "ArithmeticError" in text and "private-error" not in text


def test_shutdown_drains_classified_warnings_without_user_data(tmp_path: Path):
    logger = logging.getLogger("solin.test")
    previous = list(logging.getLogger("solin").handlers)
    with desktop_log(tmp_path) as diagnostics:
        assert diagnostics is not None
        try:
            raise ValueError("private-content")
        except ValueError:
            logger.exception("Failed to read %s", "private-path")
        warning = QQmlError()
        warning.setUrl(QUrl.fromLocalFile(str(tmp_path / "private-path" / "View.qml")))
        warning.setLine(42)
        warning.setDescription('QML Dialog: Binding loop detected for property "implicitHeight"')
        diagnostics.qml_warnings([warning])
        warning.setDescription("Cannot open: https://example.org/private-content")
        diagnostics.qml_warnings([warning])
    text = (tmp_path / "logs/solin.log").read_text(encoding="utf-8")
    assert VERSION in text and "ValueError" in text
    assert "View.qml:42" in text and "implicitHeight" in text
    assert "Cannot open resource" in text
    assert "private-" not in text and "example.org" not in text
    assert logging.getLogger("solin").handlers == previous


def test_dynamic_metadata_cannot_persist_paths_or_untyped_values(tmp_path: Path):
    class Detail(StrEnum):
        PATH = r"C:\Users\private-person\media"

    # A dynamic producer can bypass the type checker at the logging boundary.
    emit: Any = report
    with desktop_log(tmp_path):
        emit("camera.test", count=2, path=Detail.PATH, raw="private", **{"/home/private": 1})
        emit("C:/Users/private-person/Downloads/test.mp4")
        logging.getLogger("solin./Users/private-person/player").warning("test")
    text = (tmp_path / "logs/solin.log").read_text(encoding="utf-8")
    assert "camera.test" in text and "count=2" in text
    assert "private" not in text and "Users" not in text


def test_rotation_limits_disk_usage(tmp_path: Path):
    with patch("solin.diagnostics._FILE_BYTES", 128), desktop_log(tmp_path):
        for _ in range(20):
            logging.getLogger("solin.test").warning("Problem")
    files = list((tmp_path / "logs").glob("solin.log*"))
    assert 1 < len(files) <= 6


def test_unavailable_log_directory_does_not_prevent_startup(tmp_path: Path):
    (tmp_path / "logs").touch()
    with desktop_log(tmp_path) as diagnostics:
        assert diagnostics is None
