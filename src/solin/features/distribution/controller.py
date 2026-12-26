"""Compose application updates and profile notices at the desktop boundary."""

from pathlib import Path
from typing import cast

from PySide6.QtCore import Property, QLocale, QObject, Signal, Slot

from solin.core.languages import resolve_locale
from solin.core.tasks import Tasks
from solin.core.updates.coordinator import UpdateCoordinator
from solin.core.updates.installer import UpdateInstaller
from solin.core.updates.policy import UpdateAction, UpdateInfo
from solin.features.profiles.controller import ProfileController
from solin.features.profiles.session import ProfileSession

from . import storage
from .inbox import Inbox


class Distribution(QObject):
    changed = Signal()
    transferChanged = Signal()
    installRequested = Signal()
    closeRequested = Signal()

    def __init__(
        self, path: Path, directory: Path, profiles: ProfileController, parent: QObject, *, automatic: bool
    ):
        super().__init__(parent)
        self._profiles = profiles
        self._path = path
        self._disk = Tasks(self, concurrency=1)
        self._options: storage.Options | None = None
        self._automatic = automatic
        self._saving = self._save_failed = self._closed = self._started = False
        self._language = ""
        self._state = "idle"
        self._percent = -1
        self._approved: frozenset[str] = frozenset()
        self._inbox = Inbox(path, self._disk, self, automatic=automatic)
        self._updates = UpdateCoordinator(
            self,
            directory=directory,
            language=lambda: self._language,
            receive_beta=lambda: bool(self._options and self._options.beta),
        )
        self._installer = UpdateInstaller(self, directory=directory)
        profiles.sessionChanged.connect(self._bind)
        profiles.retiring.connect(self.cancelInstall)
        profiles.failed.connect(self._close_failed)
        self._updates.statusChanged.connect(self._sync_offer)
        self._installer.prepared.connect(self._prepared)
        self._updates.showBetaHistoryChanged.connect(self._history_changed)
        self._installer.progress.connect(self._progress)
        self._installer.failed.connect(lambda _: self._set_state("failed"))
        self._installer.cancelled.connect(self._cancelled)
        self._installer.finished.connect(lambda _: self._set_state("finished"))
        self._installer.ready.connect(self._ready)

    @Property(QObject, constant=True)
    def updates(self) -> UpdateCoordinator:
        return self._updates

    @Property(QObject, constant=True)
    def inbox(self) -> Inbox:
        return self._inbox

    @Property(bool, notify=changed)
    def receiveBeta(self) -> bool:
        return bool(self._options and self._options.beta)

    @Property(bool, notify=changed)
    def writable(self) -> bool:
        return self._options is not None and not self._saving

    @Property(bool, notify=changed)
    def saveFailed(self) -> bool:
        return self._save_failed

    @Property(bool, notify=changed)
    def upgraded(self) -> bool:
        return bool(self._options and self._options.upgraded)

    @property
    def _session(self) -> ProfileSession | None:
        return cast(ProfileSession | None, self._profiles.session)

    @Slot()
    def _bind(self) -> None:
        session = self._session
        if not session:
            self._inbox.bind("", "", "")
            return
        session.settings.languageChanged.connect(self._apply)
        if self._options:
            self._apply()
        elif not self._saving:
            self._save()

    @Slot()
    def _apply(self) -> None:
        session = self._session
        if not session or not self._options:
            return
        language = resolve_locale(session.settings.data.options.language or QLocale.system().name())
        changed = language != self._language
        self._language = language
        self._inbox.bind(
            session.profile_id, session.settings.interface_media_code, self._options.installation
        )
        if not self._started:
            self._started = True
            if self._options.upgraded:
                self._installer.cleanup_installed()
            if self._automatic:
                self._updates.start()
        elif changed:
            self._updates.preferences_changed()

    @Slot(bool)
    def setReceiveBeta(self, enabled: bool) -> None:
        if self.writable and self.receiveBeta != enabled:
            self._save(beta=enabled)

    @Slot()
    def _history_changed(self) -> None:
        if self.writable and self._options and self._updates.showBetaHistory != self._options.history_beta:
            self._save(history=self._updates.showBetaHistory)

    @Slot()
    def retrySettings(self) -> None:
        if not self._saving:
            self._save()

    def _save(self, *, beta: bool | None = None, history: bool | None = None) -> None:
        self._saving = True
        self.changed.emit()
        path = self._path

        def done(options: storage.Options | None) -> None:
            first = self._options is None
            self._save_failed = options is None
            if options:
                self._options = options
            if self._options and self._updates.showBetaHistory != self._options.history_beta:
                self._updates.showBetaHistory = self._options.history_beta
            self._saving = False
            self.changed.emit()
            if first and options:
                self._apply()
            elif options and beta is not None:
                self._updates.preferences_changed()

        self._disk.start(lambda _: storage.settings(path, beta=beta, history=history), done)

    @Property(str, notify=transferChanged)
    def transfer(self) -> str:
        return self._state

    @Property(int, notify=transferChanged)
    def percent(self) -> int:
        return self._percent

    def _set_state(self, state: str) -> None:
        self._state = state
        self.transferChanged.emit()

    @Property(bool, notify=transferChanged)
    def transferring(self) -> bool:
        return self._state in {"restoring", "downloading", "installing", "closing"}

    @Property(bool, notify=transferChanged)
    def packageReady(self) -> bool:
        return self._installer.has_package(self._updates.offer)

    @Slot()
    def _sync_offer(self) -> None:
        if self._closed:
            return
        if self.transferring:
            # A language refresh may keep the same download. Never launch a superseded offer.
            if self._state in {"installing", "restoring"}:
                self._installer.abort()
            return
        info = self._updates.offer
        if info is None:
            self._set_state("idle")
        elif self._installer.has_package(info):
            self._set_state("ready")
        else:
            self._set_state("restoring")
            self._installer.restore(info)

    @Slot(object)
    def _prepared(self, info: UpdateInfo) -> None:
        if info.same_package(self._updates.offer):
            self._set_state("ready" if self.packageReady else "idle")
        else:
            self._set_state("idle")
            self._sync_offer()

    @Slot(int)
    def _progress(self, percent: int) -> None:
        self._percent = percent
        self.transferChanged.emit()

    @Slot()
    def download(self) -> None:
        info = self._updates.offer
        if self._closed or not info or not self.writable or self.transferring or self.packageReady:
            return
        self._percent = -1
        self._set_state("downloading")
        self._installer.download(info)

    @Slot()
    def requestInstall(self) -> None:
        info = self._updates.offer
        if self._closed or not info or not self.writable or self.transferring or not self.packageReady:
            return
        if info.action == UpdateAction.INSTALL:
            if self._session and not self._profiles.busy:
                self.installRequested.emit()
        else:
            self._set_state("installing")
            self._installer.install(info)

    @Slot(str, "QStringList")
    def confirmInstall(self, version: str, reasons: list[str]) -> None:
        info, session = self._updates.offer, self._session
        if (
            self._closed
            or not info
            or info.action != UpdateAction.INSTALL
            or info.version.display_version != version
            or not self.packageReady
            or self.transferring
            or not self.writable
            or not session
            or self._profiles.busy
        ):
            return
        self._approved = frozenset(reasons)
        if not self._approved.issuperset(session.interruptionReasons()):
            self.installRequested.emit()
            return
        self._set_state("installing")
        self._installer.install(info)

    @Slot()
    def cancelInstall(self) -> None:
        if self._state == "installing":
            self._installer.abort()

    @Slot()
    def cancel(self) -> None:
        if self._state == "downloading":
            self._installer.abort()

    @Slot()
    def _cancelled(self) -> None:
        self._set_state("idle")
        self._sync_offer()

    @Slot()
    def _ready(self) -> None:
        session = self._session
        if self._closed or not session or self._profiles.busy or not self.packageReady:
            self._installer.abort()
            return
        if not self._approved.issuperset(session.interruptionReasons()):
            # Release the waiting setup before asking again. Its native wait has a timeout.
            self._installer.abort()
            self.requestInstall()
            return
        self._set_state("closing")
        self.closeRequested.emit()

    @Slot(str)
    def _close_failed(self, _: str) -> None:
        if self._state == "closing":
            self._installer.abort()

    @Slot()
    def acceptClose(self) -> None:
        if self._state == "closing":
            self._installer.accept_shutdown()

    @Slot()
    def shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._updates.shutdown()
        self._installer.shutdown()
        self._inbox.shutdown()
        self._disk.shutdown(cancel_pending=False)
