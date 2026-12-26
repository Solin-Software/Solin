"""Locale-aware clock readings that include seconds, which Qt's short formats omit."""

import re

from PySide6.QtCore import QLocale, QTime

_MINUTES = re.compile(r"([^\w\s])mm")


def clock_text(locale: QLocale, time: QTime) -> str:
    """Repeat the locale's own separator, such as the period in H.mm."""
    pattern = locale.timeFormat(QLocale.FormatType.ShortFormat)
    return locale.toString(time, _MINUTES.sub(r"\1mm\1ss", pattern))
