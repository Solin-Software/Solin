"""Output geometry shared by browser and image framing."""

from collections.abc import Callable
from math import isfinite

from PySide6.QtCore import QSize


class ProjectionGeometry:
    def __init__(self, output_size: Callable[[], QSize] = QSize) -> None:
        self._output_size = output_size

    def aspect_ratio(self) -> float:
        """Sample the first active output when locking, before any operator-side scaling."""
        size = self._output_size()
        if size.isEmpty():
            return 16 / 9
        ratio = size.width() / size.height()
        return ratio if isfinite(ratio) else 16 / 9
