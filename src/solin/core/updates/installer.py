"""Worker-owned update transfer and a desktop-approved installation handoff."""

import asyncio
import sys
from collections.abc import Callable
from enum import Enum, auto
from pathlib import Path
from threading import Event

import aiohttp
from PySide6.QtCore import QObject, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices

from solin.core.http_tasks import Cancellation
from solin.core.tasks import Tasks

from . import windows
from .download import VerifiedPackage, cached_package, cleanup_pending_update, download_package
from .policy import UpdateAction, UpdateInfo


def windows_installation_present() -> bool:
    return windows.installation() is not None or windows.has_uninstaller()


def windows_auto_update_available() -> bool:
    return windows.installation(automatic=True) is not None


class _Phase(Enum):
    RESTORE = auto()
    DOWNLOAD = auto()
    INSTALL = auto()


class _Transfer:
    def __init__(
        self, phase: _Phase, info: UpdateInfo, directory: Path, progress: Callable[[int], None]
    ) -> None:
        self.phase = phase
        self.progress = progress
        self.info = info
        self.directory = directory
        self.cancellation = Cancellation()
        self.package: VerifiedPackage | None = None
        self.setup: windows.WindowsSetup | None = None
        self.error = ""

    def run(self, _: Event) -> None:
        try:
            if self.phase == _Phase.DOWNLOAD:
                self.package = self.cancellation.run(
                    download_package(self.info, self.directory, self.cancellation, self.progress)
                )
                self.progress(100)
            elif self.phase == _Phase.INSTALL and self.info.action == UpdateAction.INSTALL:
                # The Windows adapter rehashes the locked file immediately before launch.
                assert self.package is not None
                if not self.package.unchanged():
                    raise ValueError("Setup changed after download")
                self.setup = windows.WindowsSetup()
                with self.cancellation.interruptible(self.setup.cancel):
                    self.setup.start(self.package.path, self.info.asset, self.cancellation)
            else:
                self.package = cached_package(self.info, self.directory, self.cancellation)
        except asyncio.CancelledError:
            return
        except aiohttp.ClientError:
            # Client errors may contain a signed release URL.
            self.error = "Update request failed or timed out"
        except Exception as exc:  # noqa: BLE001 - never let a worker failure start a handoff
            self.error = str(exc) or type(exc).__name__


class UpdateInstaller(QObject):
    """Single-flight installer. The shell owns its lifetime and all quit decisions."""

    _received = Signal(int)
    progress = Signal(int)
    failed = Signal(str)
    cancelled = Signal()
    finished = Signal(str)
    prepared = Signal(object)
    ready = Signal()

    def __init__(self, parent: QObject | None = None, *, directory: Path) -> None:
        super().__init__(parent)
        self._directory = directory.absolute()
        self._transfer: _Transfer | None = None
        self._pending: windows.WindowsSetup | None = None
        self._staged: tuple[UpdateInfo, VerifiedPackage] | None = None
        self._closed = False
        self._received.connect(self._progress)
        self._tasks = Tasks(self, concurrency=1)

    def cleanup_installed(self) -> None:
        if sys.platform == "win32" and not self._closed:
            cache = self._directory
            self._tasks.start(lambda _: cleanup_pending_update(cache), lambda _: None)

    def has_package(self, info: UpdateInfo | None) -> bool:
        return self._staged is not None and self._staged[0].same_package(info)

    def restore(self, info: UpdateInfo) -> None:
        self._start(_Phase.RESTORE, info)

    def download(self, info: UpdateInfo) -> None:
        self._start(_Phase.DOWNLOAD, info)

    def install(self, info: UpdateInfo) -> None:
        if self.has_package(info):
            self._start(_Phase.INSTALL, info)

    def _start(self, phase: _Phase, info: UpdateInfo) -> None:
        if self._closed or self._transfer is not None or self._pending is not None:
            return
        transfer = _Transfer(phase, info, self._directory, self._received.emit)
        if phase == _Phase.INSTALL and self._staged:
            transfer.package = self._staged[1]
        else:
            self._staged = None
        self._transfer = transfer
        self._tasks.start(transfer.run, self._complete)

    @Slot(int)
    def _progress(self, percent: int) -> None:
        transfer = self._transfer
        if transfer is not None and not transfer.cancellation.is_set():
            self.progress.emit(percent)

    def _complete(self, _: None) -> None:
        transfer = self._transfer
        if transfer is None:
            return
        self._transfer = None
        if transfer.phase == _Phase.RESTORE and not self._closed and not transfer.cancellation.is_set():
            if transfer.package is not None:
                self._staged = transfer.info, transfer.package
            self.prepared.emit(transfer.info)
            return
        if transfer.cancellation.is_set() or transfer.error or transfer.package is None:
            if transfer.setup:
                transfer.setup.close()
            if not self._closed:
                if transfer.cancellation.is_set():
                    self.cancelled.emit()
                else:
                    self._staged = None
                    self.failed.emit(transfer.error or "Update package unavailable")
            return
        if transfer.phase == _Phase.DOWNLOAD:
            self._staged = transfer.info, transfer.package
            self.prepared.emit(transfer.info)
            return
        if transfer.setup is not None:
            self._pending = transfer.setup
            self.ready.emit()
            return
        if not transfer.package.unchanged():
            self._staged = None
            self.failed.emit("Update package changed after verification")
            return
        package = transfer.package.path
        target = package.parent if transfer.info.action == UpdateAction.REVEAL else package
        if QDesktopServices.openUrl(QUrl.fromLocalFile(str(target))):
            self.finished.emit(str(package))
        else:
            self.failed.emit("Unable to open the downloaded update")

    @Slot()
    def abort(self) -> None:
        if self._transfer is not None:
            self._transfer.cancellation.cancel()
        elif self._pending is not None:
            self._pending.close()
            self._pending = None
            if not self._closed:
                self.cancelled.emit()

    @Slot()
    def accept_shutdown(self) -> None:
        if self._pending is not None:
            self._closed = True
            self._pending.close(accepted=True)
            self._pending = None

    @Slot()
    def shutdown(self) -> None:
        self._closed = True
        self.abort()
        self._tasks.shutdown()
        if self._transfer is not None:
            self._complete(None)
