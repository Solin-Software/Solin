"""Desktop clipboard access for explicit copy commands on the GUI thread."""

from PySide6.QtGui import QGuiApplication


def copy_text(text: str) -> bool:
    if not text:
        return False
    clipboard = QGuiApplication.clipboard()
    if clipboard is None:
        return False
    # QClipboard.setText has no result. Check that the platform accepted the write.
    clipboard.setText(text)
    return clipboard.text() == text
