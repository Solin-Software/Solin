"""Headless LibreOffice export in a private, disposable user profile."""

import os
import shutil
import signal
import subprocess
import sys
from contextlib import suppress
from pathlib import Path
from time import monotonic

from .limits import Cancelled, check, check_size

_COMPOUND = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_ZIP = b"PK\x03\x04"
SIGNATURES = {
    ".pptx": _ZIP,
    ".ppt": _COMPOUND,
    ".odp": _ZIP,
    ".docx": _ZIP,
    ".doc": _COMPOUND,
    ".odt": _ZIP,
    ".rtf": rb"{\rtf",
}
EXTENSIONS = frozenset(SIGNATURES)
_TIMEOUT = 120.0


def executable() -> str | None:
    candidates = ["soffice", "libreoffice"]
    if sys.platform == "darwin":
        candidates.append("/Applications/LibreOffice.app/Contents/MacOS/soffice")
    elif sys.platform == "win32":
        for key in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)"):
            if root := os.environ.get(key):
                candidates.append(str(Path(root) / "LibreOffice/program/soffice.exe"))
    return next((path for name in candidates if (path := shutil.which(name))), None)


def _stop(process: subprocess.Popen[bytes]) -> None:
    # The launcher can have a separate soffice.bin child using the private profile.
    if sys.platform == "win32":
        with suppress(OSError, subprocess.TimeoutExpired):
            subprocess.run(
                [
                    str(Path(os.environ["SYSTEMROOT"]) / "System32/taskkill.exe"),
                    "/T",
                    "/F",
                    "/PID",
                    str(process.pid),
                ],
                capture_output=True,
                timeout=3,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
    else:
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
    if process.poll() is None:
        process.kill()
    process.wait(timeout=3)


def export_pdf(source: Path, cancelled: Cancelled) -> Path:
    binary = executable()
    if not binary:
        raise RuntimeError("LibreOffice is unavailable")
    folder = source.parent
    pdf = source.with_suffix(".pdf")
    command = [
        binary,
        "--headless",
        "--norestore",
        "--nolockcheck",
        "--nofirststartwizard",
        f"-env:UserInstallation={(folder / 'profile').as_uri()}",
        "--convert-to",
        "pdf",
        "--outdir",
        str(folder),
        str(source),
    ]
    check(cancelled)
    deadline = monotonic() + _TIMEOUT
    process = subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=sys.platform != "win32",
        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
    )
    try:
        while True:
            check(cancelled)
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError("LibreOffice export timed out")
            try:
                status = process.wait(timeout=min(remaining, 0.1))
                break
            except subprocess.TimeoutExpired:
                if pdf.is_file() and (size := pdf.stat().st_size):
                    check_size(size)
    finally:
        if process.poll() is None:
            _stop(process)
    check(cancelled)
    if status or not pdf.is_file() or pdf.is_symlink():
        raise RuntimeError("LibreOffice failed to export a PDF")
    check_size(pdf.stat().st_size)
    return pdf
