"""Reproduce the Windows Qt watcher crash and verify owner-thread cleanup."""

from __future__ import annotations

import argparse
import ctypes
import gc
from ctypes import wintypes
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from weakref import ref

from PySide6.QtCore import QCoreApplication, QEvent, QObject
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from solin.core.ingest.watched_folder import WatchedFolderWatcher


def dispatch_windows_message() -> None:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentThreadId.argtypes = ()
    kernel32.GetCurrentThreadId.restype = wintypes.DWORD
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    post = user32.PostThreadMessageW
    post.argtypes = (wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    post.restype = wintypes.BOOL
    wm_app = 0x8000
    if not post(kernel32.GetCurrentThreadId(), wm_app, 0, 0):
        raise ctypes.WinError(ctypes.get_last_error())
    QTest.qWait(100)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owned", action="store_true", help="Destroy the watch on the GUI thread.")
    args = parser.parse_args()
    if sys.platform != "win32":
        parser.error("This diagnostic requires Windows")
    app = QApplication(["watcher-lifetime", "-platform", "offscreen"])
    gc.disable()
    with TemporaryDirectory() as directory:
        owner = QObject(app) if args.owned else None
        watcher = WatchedFolderWatcher(owner)
        watcher.set_root(str(Path(directory)))
        # Hold the wrapper for cyclic collection and choose the collecting thread explicitly.
        watcher.diagnostic_cycle = watcher
        watched = ref(watcher)
        if owner is not None:
            owner.deleteLater()
            QCoreApplication.sendPostedEvents(owner, QEvent.Type.DeferredDelete)
        del watcher
        collector = Thread(target=gc.collect)
        collector.start()
        collector.join()
        assert watched() is None, "The diagnostic watcher was retained"
        host = QWidget()
        host.show()
        print("Dispatching a Win32 message after worker GC", flush=True)
        dispatch_windows_message()
        print("The GUI event dispatcher survived", flush=True)


if __name__ == "__main__":
    main()
