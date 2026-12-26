"""Session-owned PDF export for the current timer schedule."""

import re
from functools import partial
from pathlib import Path
from threading import Event
from typing import TYPE_CHECKING

from PySide6.QtCore import Property, QLocale, QObject, QUrl, Signal, Slot

from solin.core.languages import resolve_locale
from solin.core.tasks import Tasks

from .report_data import Labels, build_report
from .report_pdf import write_pdf
from .snapshots import Plan, Reading

if TYPE_CHECKING:
    from ..profiles.preferences import Preferences
    from .service import Timers


def _export(path: Path, plan: Plan, reading: Reading, labels: Labels, language: str, stop: Event) -> bool:
    report = build_report(plan, reading, labels, language, stop)
    return report is not None and not stop.is_set() and write_pdf(path, report, stop)


class ReportExporter(QObject):
    finished = Signal(bool)
    busyChanged = Signal()
    idle = Signal()

    def __init__(self, timers: "Timers", preferences: "Preferences", parent: QObject):
        super().__init__(parent)
        self._timers = timers
        self._preferences = preferences
        self._tasks = Tasks(self, concurrency=1)
        self._tasks.idle.connect(self._idle)
        self.destroyed.connect(self._tasks.shutdown)
        self._closed = False
        self._joined = False

    @property
    def running(self) -> bool:
        return not self._joined and self._tasks.running

    @Property(bool, notify=busyChanged)
    def busy(self) -> bool:
        return self.running

    @Slot(result=str)
    def suggestedFilename(self) -> str:
        plan = self._timers.plan
        if not plan:
            return "Solin timer.pdf"
        if plan.custom:
            name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", plan.custom.title).strip(" .")
            # Leave room for the prefix and extension on filesystems with a 255-byte name limit.
            name = name.encode("utf-8")[:230].decode("utf-8", errors="ignore").rstrip(" .")
            return f"Solin timer {name or 'schedule'}.pdf"
        return f"Solin timer {plan.week.isoformat()} {plan.meeting.value}.pdf"

    @Slot(QUrl)
    def export(self, url: QUrl) -> None:
        if self._closed or self.running:
            return
        plan = self._timers.plan
        reading = self._timers.parts.sample()
        path = Path(url.toLocalFile())
        if (
            not url.isValid()
            or not url.isLocalFile()
            or not url.fileName()
            or "\x00" in str(path)
            or path.name in {"", ".."}
            or not path.is_absolute()
            or not plan
            or not reading
            or self._timers.busy
            or self._timers.error == "schedule_stale"
            or self._preferences.frozen
        ):
            self.finished.emit(False)
            return
        if path.suffix.lower() != ".pdf":
            path = path.with_name(path.name + ".pdf")
        language = resolve_locale(self._preferences.data.options.language or QLocale.system().name())
        job = partial(_export, path, plan, reading, Labels.capture(plan), language)
        self._tasks.start(job, self._done)
        self.busyChanged.emit()

    def _done(self, success: bool | None) -> None:
        self.finished.emit(bool(success))

    @Slot()
    def _idle(self) -> None:
        if self._joined:
            return
        self.busyChanged.emit()
        if not self.running:
            self.idle.emit()

    def close(self) -> None:
        self._closed = True
        self._tasks.close()

    def shutdown(self) -> None:
        if self._joined:
            return
        self.close()
        self._tasks.shutdown()
        pending = self._tasks.running
        self._joined = True
        if pending:
            self.busyChanged.emit()
            self.idle.emit()
