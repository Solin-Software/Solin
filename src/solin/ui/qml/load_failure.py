"""Native fallback for a page whose QML could not be loaded."""

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtWidgets import QLabel, QPushButton, QVBoxLayout, QWidget


class QmlPageLoadFailure(QWidget):
    retry_requested = Signal()

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._message = QLabel(self)
        self._message.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._message.setWordWrap(True)
        self._retry = QPushButton(self)
        self._retry.clicked.connect(self.retry_requested)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(12)
        layout.addStretch()
        layout.addWidget(self._message)
        layout.addWidget(self._retry, alignment=Qt.AlignmentFlag.AlignHCenter)
        layout.addStretch()
        self._retranslate()

    def set_retry_enabled(self, enabled: bool) -> None:
        self._retry.setEnabled(enabled)

    def changeEvent(self, event: QEvent) -> None:  # noqa: N802 - Qt override
        super().changeEvent(event)
        if event.type() is QEvent.Type.LanguageChange:
            self._retranslate()

    def _retranslate(self) -> None:
        self._message.setText(self.tr("Could not load this page."))
        self._retry.setText(self.tr("Try again"))
