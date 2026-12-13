"""Qt file-dialog adapter for timer schedule PDF export."""

from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QStandardPaths
from PySide6.QtWidgets import QFileDialog, QWidget

from ..core.rendering.timer_report_pdf import TimerPdfReport
from ..ui.notifications import NotificationCenter

log = logging.getLogger(__name__)

class TimerPdfExportController:
    def __init__(self, parent: QWidget | None, notifications: NotificationCenter) -> None:
        self._parent = parent
        self._notifications = notifications

    def export(self, report: TimerPdfReport) -> None:
        documents = QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.DocumentsLocation
        )
        base_dir = Path(documents) if documents else Path.home()
        default_path = base_dir / report.filename
        path, _ = QFileDialog.getSaveFileName(
            self._parent,
            QCoreApplication.translate("TimerPdfExport", "Export PDF"),
            str(default_path),
            QCoreApplication.translate("TimerPdfExport", "PDF files (*.pdf)"),
        )
        if not path:
            return
        if not path.lower().endswith(".pdf"):
            path += ".pdf"

        try:
            report.write(path)
        except Exception as exc:  # noqa: BLE001 - PDF export adapter boundary
            log.exception("Timer PDF export failed")
            self._notifications.error(
                QCoreApplication.translate(
                    "TimerPdfExport", "Could not export the timer PDF:\n{error}",
                ).format(error=exc),
                title=QCoreApplication.translate("TimerPdfExport", "Export failed"),
            )
            return

        self._notifications.success(
            QCoreApplication.translate("TimerPdfExport", "Saved to:\n{path}").format(path=path),
            title=QCoreApplication.translate("TimerPdfExport", "PDF exported"),
        )
