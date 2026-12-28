"""Common Qt gestures and read-only selection state for text and audio."""

from PySide6.QtCore import Property, QObject, Signal, Slot

from .selection import VerseSelection, range_label


class Passage[T: VerseSelection](QObject):
    selectionChanged = Signal()
    versesChanged = Signal()

    def __init__(self, parent: QObject):
        super().__init__(parent)
        self._selection: T | None = None

    def _update(self, *, verses: bool = False) -> None:
        if verses:
            self.versesChanged.emit()
        self.selectionChanged.emit()

    @Slot(int)
    def selectVerse(self, number: int) -> None:
        if self._selection:
            self._selection.choose(number)
            self._update()

    @Slot(int)
    def removeInterval(self, index: int) -> None:
        if self._selection:
            self._selection.remove(index)
            self._update()

    @Slot()
    def selectAll(self) -> None:
        if self._selection:
            self._selection.reset(True)
            self._update()

    @Slot()
    def clearSelection(self) -> None:
        if self._selection:
            self._selection.reset(False)
            self._update()

    @Property(list, notify=versesChanged)
    def verses(self) -> list[int]:
        return list(self._selection.grid_verses) if self._selection else []

    @Property(list, notify=selectionChanged)
    def selected(self) -> list[int]:
        return self._selection.selected if self._selection else []

    @Property(list, notify=selectionChanged)
    def intervals(self) -> list[str]:
        return [range_label(*pair) for pair in self._selection.intervals] if self._selection else []

    anchor = Property(
        int, lambda self: self._selection.anchor if self._selection else 0, notify=selectionChanged
    )
    whole = Property(
        bool, lambda self: bool(self._selection and self._selection.whole), notify=selectionChanged
    )
