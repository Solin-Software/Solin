"""Serialize profile transitions with pending writes and asynchronous media teardown."""

from concurrent.futures import Future
from pathlib import Path

from PySide6.QtCore import Property, QCollator, QLocale, QObject, Qt, QTimer, QUrl, Signal, Slot

from solin.core.jw.language_catalog import LanguageCatalog

from ..meetings.model import Schedule
from .legacy import LegacySource
from .model import BackgroundSongOptions, Options, ProfileData
from .repository import name_key, normalize_name
from .session import ProfileSession
from .worker import Command, Result, StorageWorker


def _initials(name: str) -> str:
    parts = name.split()
    picks = (parts[0], parts[-1]) if len(parts) > 1 else parts
    return "".join(part[0] for part in picks if part[0].isalnum()).upper()[:2]


class ProfileController(QObject):
    catalogChanged = Signal()
    sessionChanged = Signal()
    checkpointRequested = Signal()
    busyChanged = Signal()
    retiring = Signal()
    succeeded = Signal(str, arguments=["action"])
    failed = Signal(str, arguments=["reason"])
    closeReady = Signal()
    importReady = Signal(str, list, arguments=["name", "skipped"])
    profileImported = Signal(str, str, arguments=["key", "name"])
    profileExported = Signal()

    def __init__(
        self,
        database: Path,
        parent: QObject,
        *,
        legacy: LegacySource | None = None,
        cache: Path | None = None,
    ):
        super().__init__(parent)
        self._cache = cache
        self._languages = LanguageCatalog(cache or database.parent / "cache", self)
        self._catalog: dict[str, str] = {}
        self._session: ProfileSession | None = None
        self._operation: Command | None = None
        self._saving: Future[Result] | None = None
        self._prepared: Result | None = None
        self._reviewing = False
        self._stopped = False
        self._worker = StorageWorker(database, self, legacy=legacy)
        self._worker.completed.connect(self._completed)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(180)
        self._timer.timeout.connect(self._flush)
        parent.destroyed.connect(self.shutdown)
        self._worker.start()

    @Property(bool, notify=busyChanged)
    def busy(self) -> bool:
        return self._operation is not None

    @Property(QObject, notify=sessionChanged)
    def session(self) -> ProfileSession | None:
        return self._session

    @Property(QObject, constant=True)
    def languageCatalog(self) -> LanguageCatalog:
        return self._languages

    @Property(str, notify=sessionChanged)
    def activeId(self) -> str:
        return self._session.profile_id if self._session else ""

    @Property(list, notify=catalogChanged)
    def catalog(self) -> list[dict[str, str]]:
        return [dict(key=key, name=name, initials=_initials(name)) for key, name in self._catalog.items()]

    @Slot(str)
    def sort(self, language: str) -> None:
        collator = QCollator(QLocale(language))
        collator.setNumericMode(True)
        ordered = sorted(self._catalog.items(), key=lambda item: collator.sortKey(item[1]))
        if list(self._catalog.items()) != ordered:
            self._catalog = dict(ordered)
            self.catalogChanged.emit()

    @Slot(str, str, result=str)
    def nameError(self, name: str, excluding: str) -> str:
        try:
            candidate = name_key(normalize_name(name))
        except ValueError:
            return "invalid"
        if any(k != excluding and name_key(v) == candidate for k, v in self._catalog.items()):
            return "duplicate"
        return ""

    @Slot()
    def start(self) -> None:
        if not self._session:
            self._begin(Command("start"))

    @Slot()
    def skipImport(self) -> None:
        if not self._session:
            self._begin(Command("start", skip_import=True))

    @Slot(str, str, result=bool)
    def endsSession(self, action: str, key: str) -> bool:
        return self._session is not None and Command(action, key).replaces_session(self._session.profile_id)

    @Slot()
    def leave(self) -> None:
        if self._session:
            self._begin(Command("leave"))

    @Slot(str)
    def activate(self, key: str) -> None:
        if key != self.activeId:
            self._begin(Command("open", key))

    @Slot(str, "QVariantMap")
    def create(self, name: str, setup: dict) -> None:
        if self._session or self.busy:
            return
        try:
            options = Options(
                language=setup["language"],
                media_language=setup["mediaLanguage"],
                theme=setup["theme"],
                meetings_auto_download=setup["meetingsAutoDownload"],
            )
            if not options.language or not options.media_language:
                raise ValueError("Both languages are required")
            schedule = setup.get("schedule")
            times = Schedule.from_map(schedule) if schedule else None
            data = ProfileData(
                options=options,
                schedule=times,
                background_song=BackgroundSongOptions(enabled=times is not None),
            )
        except (KeyError, ValueError, TypeError):
            self.failed.emit("invalid")
            return
        self._named("create", "", name, data)

    @Slot(str, str)
    def rename(self, key: str, name: str) -> None:
        self._named("rename", key, name, ProfileData())

    def _named(self, action: str, key: str, name: str, values: ProfileData) -> None:
        if self.busy:
            return
        if error := self.nameError(name, key):
            self.failed.emit(error)
            return
        self._begin(Command(action, key, normalize_name(name), values))

    @Slot(str)
    def remove(self, key: str) -> None:
        self._begin(Command("remove", key))

    @Slot(str, QUrl)
    def exportProfile(self, key: str, file: QUrl) -> None:
        self._begin(Command("profileWrite", key, path=Path(file.toLocalFile())))

    @Slot(QUrl)
    def inspectProfile(self, file: QUrl) -> None:
        self._begin(Command("profileRead", path=Path(file.toLocalFile())))

    @Slot()
    def confirmImport(self) -> None:
        if self._reviewing:
            self._begin(Command("profileImport"))

    @Slot()
    def cancelImport(self) -> None:
        if self._reviewing and not self._stopped:
            self._reviewing = False
            self._worker.submit(Command("cancelImport"))

    @Slot(result=bool)
    def requestClose(self) -> bool:
        if self.busy:
            return False
        self.checkpointRequested.emit()
        if self._saving or (
            self._session
            and (self._session.settings.pending or self._session.saving or self._session.running)
        ):
            self._begin(Command("close"))
            return False
        return True

    def _begin(self, command: Command) -> None:
        if self.busy or self._stopped:
            return
        # A failed close returns to the open review. Final shutdown disposes its copy.
        if command.action not in ("profileImport", "close"):
            self.cancelImport()
        if self._session and (
            command.replaces_session(self._session.profile_id)
            or (command.action == "profileWrite" and command.profile_id == self.activeId)
        ):
            self.checkpointRequested.emit()
        self._operation = command
        if self._session:
            retiring = command.replaces_session(self._session.profile_id) or command.action == "close"
            if retiring:
                self._session.player.cancel_selection()
            self._session.freeze(True, retiring)
        self.busyChanged.emit()
        self._timer.stop()
        self._flush()

    @Slot()
    def _flush(self) -> None:
        if self._saving or self._stopped:
            return
        if self._session and self._session.settings.pending:
            prefs = self._session.settings
            self._saving = self._worker.submit(
                Command("save", self._session.profile_id, changes=prefs.take_changes())
            )
        elif self._operation:
            if self._session and self._session.saving:
                return
            if self._operation.action == "close":
                self._retire(Result(self._operation))
            else:
                if self._operation.action == "profileImport":
                    self._reviewing = False
                self._worker.submit(self._operation)

    @Slot(bool)
    def _edit_saved(self, success: bool) -> None:
        if self._operation and not self._stopped:
            if success:
                self._flush()
            else:
                self._release()

    @Slot()
    def retrySave(self) -> None:
        if not self.busy:
            self._flush()

    @Slot()
    def discardAndClose(self) -> None:
        if self.busy or self._saving or not self._session:
            return
        self._timer.stop()
        self._session.settings.take_changes()
        self._begin(Command("close"))

    def _release(self, *, retired: bool = False) -> None:
        if self._operation is not None:
            if self._operation.action == "profileImport" and self._reviewing:
                # The review was accepted, but a pending edit failed before submission.
                self.cancelImport()
            session = self._session if not retired else None
            if session:
                session.freeze(False)
            self._operation = None
            # Reconciled preferences must reach the normal autosave path while idle.
            if session:
                session.resumed.emit()
            self.busyChanged.emit()

    @Slot(object)
    def _completed(self, result: Result) -> None:
        if self._stopped:
            return
        command = result.command
        if command.action == "cancelImport":
            return
        if command.action == "save":
            self._saving = None
            if not result.error:
                if self._operation or (
                    self._session and self._session.settings.pending and not self._timer.isActive()
                ):
                    self._flush()
                return
            assert self._session
            assert command.changes is not None
            self._session.settings.restore(command.changes)
            self._timer.stop()
        if result.error:
            reason = result.error
            if command.action == "save":
                reason = "close" if self._operation and self._operation.action == "close" else "save"
            self._release()
            self.failed.emit(reason)
            return

        if result.selected or (self._session and command.replaces_session(self._session.profile_id)):
            self._retire(result)
        else:
            self._publish(result)

    def _retire(self, result: Result) -> None:
        self._prepared = result
        if self._session:
            self.retiring.emit()
            self._session.retire()
            if self._session.running:
                self._session.activityChanged.connect(
                    self._activate_prepared, Qt.ConnectionType.QueuedConnection
                )
        self._activate_prepared()

    @Slot()
    def _activate_prepared(self) -> None:
        if self._session and self._session.running:
            return
        result, self._prepared = self._prepared, None
        if self._stopped or not result:
            return
        if result.command.action == "close":
            self._release(retired=True)
            self.closeReady.emit()
            return
        if self._session:
            self._session.deleteLater()
            self._session = None
        if result.selected:
            name = result.command.name or (result.catalog or self._catalog).get(result.selected, "")
            self._session = ProfileSession(
                result.selected,
                result.values,
                self._worker,
                self,
                self._languages,
                cache=self._cache,
                profile_name=name,
            )
            self._session.start()
            self._session.editSaved.connect(self._edit_saved)
            self._session.settings.changed.connect(self._schedule_save)
        self.sessionChanged.emit()
        self._publish(result)
        # A service may prepare room links before the session finishes activating.
        if self._session and self._session.settings.pending:
            self._schedule_save()

    @Slot()
    def _schedule_save(self) -> None:
        if not self._stopped and not self.busy:
            self._timer.start()

    def _publish(self, result: Result) -> None:
        command = result.command
        if result.catalog is not None:
            self._catalog = result.catalog
        elif command.action == "remove":
            self._catalog.pop(command.profile_id, None)
        elif command.name:
            self._catalog[result.selected or command.profile_id] = command.name
        if self._session and command.action == "rename" and command.profile_id == self._session.profile_id:
            self._session.rename(command.name)
        if command.action not in ("open", "profileRead", "profileWrite"):
            self.catalogChanged.emit()
        self._reviewing = command.action == "profileRead"
        self._release()
        self.succeeded.emit(command.action)
        if result.preview and self._reviewing:
            self.importReady.emit(result.preview.name, list(result.preview.skipped))
        elif command.action == "profileImport":
            self.profileImported.emit(command.profile_id, command.name)
        elif command.action == "profileWrite":
            self.profileExported.emit()

    @Slot()
    def shutdown(self) -> None:
        if self._stopped:
            return
        self.checkpointRequested.emit()
        self._stopped = True
        self._timer.stop()
        self._languages.close()
        if self._session:
            self._session.shutdown()
            if self._saving:
                result = self._saving.result()
                if result.error:
                    assert result.command.changes is not None
                    self._session.settings.restore(result.command.changes)
            if self._session.settings.pending:
                changes = self._session.settings.take_changes()
                self._worker.submit(Command("save", self._session.profile_id, changes=changes))
        self._languages.tasks.shutdown()
        self._worker.finish()
