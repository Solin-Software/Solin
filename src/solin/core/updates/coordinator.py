"""Engine-scoped Qt facade for independently cancellable update and history requests."""

from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import Property, QObject, QTimer, Signal, Slot

from solin.core.http_tasks import HttpRequest
from solin.core.releases.channel import UpdateChannel
from solin.core.tasks import Tasks

from .github import GitHubReleases, HistoryCursor
from .policy import UpdateInfo
from .service import CURRENT, CheckResult, HistoryResult, check_update, load_history

_START_DELAY_MS = 5000


class UpdateCoordinator(QObject):
    statusChanged = Signal()
    updateAvailable = Signal()
    historyChanged = Signal()
    historyRowsChanged = Signal()
    showBetaHistoryChanged = Signal()

    def __init__(
        self,
        parent: QObject | None = None,
        *,
        directory: Path,
        language: Callable[[], str],
        receive_beta: Callable[[], bool],
        show_beta_history: bool = False,
    ) -> None:
        super().__init__(parent)
        self._client = GitHubReleases(directory)
        self._tasks = Tasks(self, concurrency=1)
        self._language = language
        self._receive_beta = receive_beta
        self._preferences = self._read_preferences()
        self._timer = QTimer(self, singleShot=True)
        self._timer.timeout.connect(self.check)
        self._closed = False
        self._status = "idle"
        self._check: HttpRequest | None = None
        self._result: CheckResult | None = None
        self._show_beta = show_beta_history
        self._history_language: str | None = None
        self._history_request: HttpRequest | None = None
        self._history_failed = False
        self._rows: list[dict] = []
        self._cursor: HistoryCursor | None = None

    def _read_preferences(self) -> tuple[str, UpdateChannel]:
        return self._language(), UpdateChannel.BETA if self._receive_beta() else UpdateChannel.STABLE

    def start(self) -> None:
        if not self._closed and self._status == "idle" and not self._timer.isActive():
            self._preferences = self._read_preferences()
            self._timer.start(_START_DELAY_MS)

    @Slot()
    def preferences_changed(self) -> None:
        if self._closed:
            return
        current = self._read_preferences()
        if self._preferences != current and (current[1] != self._preferences[1] or self._status != "idle"):
            self.check()
        if self._history_language is not None and current[0] != self._history_language:
            self._load(reset=True)

    @Property(str, constant=True)
    def currentVersion(self) -> str:
        return CURRENT.display_version

    @Property(str, notify=statusChanged)
    def status(self) -> str:
        return self._status

    @Property(str, notify=statusChanged)
    def availableVersion(self) -> str:
        return self._result.version.display_version if self._result and self._result.version else ""

    @Property(str, notify=statusChanged)
    def action(self) -> str:
        return self._result.offer.action.value if self._result and self._result.offer else ""

    @Property(bool, notify=statusChanged)
    def isDowngrade(self) -> bool:
        return bool(self._result and self._result.offer and self._result.offer.is_downgrade)

    # PySide accepts Qt type names at runtime. An int would overflow at the 2 GiB limit.
    @Property("qlonglong", notify=statusChanged)  # pyright: ignore[reportArgumentType]
    def downloadSize(self) -> int:
        return self._result.asset.size if self._result and self._result.asset else 0

    @Property(bool, notify=statusChanged)
    def compatible(self) -> bool:
        return self._status == "available"

    @Property(str, notify=statusChanged)
    def compatibility(self) -> str:
        return self._result.compatibility.value if self._result and self._result.compatibility else ""

    @Property(str, notify=statusChanged)
    def platform(self) -> str:
        return self._result.target.platform if self._result else ""

    @Property(str, notify=statusChanged)
    def minimumOs(self) -> str:
        return self._result.asset.minimum_os if self._result and self._result.asset else ""

    @Property(str, notify=statusChanged)
    def detectedOs(self) -> str:
        return self._result.target.os_version if self._result else ""

    @Property(list, notify=statusChanged)
    def changelog(self) -> list[dict]:
        return list(self._result.changelog) if self._result else []

    @Slot()
    def check(self) -> None:
        if self._closed:
            return
        self._timer.stop()
        self._preferences = self._read_preferences()
        if self._check:
            self._check.cancel()
        self._result = None
        self._status = "checking"
        self._check = HttpRequest(
            self._tasks, partial(check_update, self._client, *self._preferences), self._checked
        )
        self.statusChanged.emit()

    def _checked(self, result: CheckResult | None) -> None:
        self._check = None
        self._result = result
        if result is None:
            self._status = "failed"
        elif result.offer:
            self._status = "available"
        elif result.version:
            self._status = "incompatible"
        else:
            self._status = "current"
        self.statusChanged.emit()
        if not self._closed and self._result is result and result and result.offer:
            self.updateAvailable.emit()

    @property
    def offer(self) -> UpdateInfo | None:
        return self._result.offer if not self._closed and self._result else None

    def _get_show_beta(self) -> bool:
        return self._show_beta

    def _set_show_beta(self, enabled: bool) -> None:
        if self._closed or self._show_beta == enabled:
            return
        self._show_beta = enabled
        if self._history_language is not None:
            self._load(reset=True)
        self.showBetaHistoryChanged.emit()

    if TYPE_CHECKING:
        # PySide's Property stub does not describe descriptor reads or assignments.
        showBetaHistory: bool
    else:
        showBetaHistory = Property(bool, _get_show_beta, _set_show_beta, notify=showBetaHistoryChanged)

    @Property(list, notify=historyRowsChanged)
    def history(self) -> list[dict]:
        return self._rows

    @Property(bool, notify=historyChanged)
    def historyLoading(self) -> bool:
        return self._history_request is not None

    @Property(bool, notify=historyChanged)
    def historyFailed(self) -> bool:
        return self._history_failed

    @Property(bool, notify=historyChanged)
    def hasMore(self) -> bool:
        return bool(self._cursor)

    @Slot()
    def loadHistory(self) -> None:
        """Activate lazily, or retry the failed page without losing preceding rows."""
        if self._closed:
            return
        if self._language() != self._history_language or (
            not self._history_request and (self._history_failed or not self._rows)
        ):
            self._load(reset=False)

    @Slot()
    def loadMore(self) -> None:
        if self._cursor and not self._history_request:
            self._load(reset=False)

    def _load(self, *, reset: bool) -> None:
        if self._closed:
            return
        if self._history_request:
            self._history_request.cancel()
        language = self._language()
        reset = reset or language != self._history_language
        if reset:
            self._rows = []
            self._cursor = None
        self._history_language = language
        self._history_failed = False
        operation = partial(load_history, self._client, language, self._show_beta, self._cursor)
        self._history_request = HttpRequest(self._tasks, operation, self._loaded)
        if reset:
            self.historyRowsChanged.emit()
        self.historyChanged.emit()

    def _loaded(self, result: HistoryResult | None) -> None:
        self._history_request = None
        self._history_failed = result is None
        if result:
            self._rows.extend(result.rows)
            self._cursor = result.remaining or None
            self.historyRowsChanged.emit()
        self.historyChanged.emit()

    @Slot()
    def shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._timer.stop()
        for request in (self._check, self._history_request):
            if request:
                request.cancel()
        self._tasks.shutdown()
