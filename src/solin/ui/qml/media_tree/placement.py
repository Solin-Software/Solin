"""One placement choice for an item being added to a media tree."""

from collections.abc import Callable, Mapping
from typing import Any

from PySide6.QtCore import QObject, Property, Signal, Slot

from solin.core.i18n.media_placement import translate_media_placement
from solin.core.media.placement import MediaPlacementOption, build_media_placement_options, resolve_media_placement


class MediaPlacementBridge(QObject):
    """Implement the MediaPlacementOverlay contract for an insertion without a preview."""

    changed = Signal()

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self._title = ""
        self._options: list[MediaPlacementOption] = []
        self._insert: Callable[[str, int], None] | None = None

    def request(self, title: str, playlist: Mapping[str, Any], insert: Callable[[str, int], None]) -> None:
        self.cancelSelection()
        options = build_media_placement_options(playlist, translate=translate_media_placement)
        if not options:
            insert(*resolve_media_placement("bottom"))
            return
        self._title = title
        self._options = options
        self._insert = insert
        self.changed.emit()

    @Property(bool, notify=changed)
    def showPlacement(self) -> bool:  # noqa: N802 - QML API
        return self._insert is not None

    @Property(list, notify=changed)
    def placementOptions(self) -> list[MediaPlacementOption]:  # noqa: N802 - QML API
        return self._options

    @Property(str, notify=changed)
    def pendingItemTitle(self) -> str:  # noqa: N802 - QML API
        return self._title

    @Property(str, constant=True)
    def pendingItemThumb(self) -> str:  # noqa: N802 - QML API
        return ""

    @Slot(str)
    def confirmPlacement(self, placement_id: str) -> None:  # noqa: N802 - QML API
        insert = self._insert
        if insert is None or not any(option["id"] == placement_id for option in self._options):
            return
        self.cancelSelection()
        insert(*resolve_media_placement(placement_id))

    @Slot()
    def cancelSelection(self) -> None:  # noqa: N802 - QML API
        if self._insert is not None:
            self._insert = None
            self._options = []
            self._title = ""
            self.changed.emit()
