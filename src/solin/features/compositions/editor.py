"""A single editable document. Only durable presets cross the repository boundary."""

from dataclasses import dataclass, replace
from pathlib import Path
from time import monotonic
from typing import Any
from uuid import uuid4

from PySide6.QtCore import Property, QCoreApplication, QObject, QUrl, Signal, Slot
from PySide6.QtGui import QColor, QFontDatabase

from .model import MAX_LAYERS, Document, Layer
from .presets import asset_path


@dataclass(frozen=True, slots=True)
class State:
    document: Document
    selection: str = ""

    def layer(self, key: str) -> Layer | None:
        return next((layer for layer in self.document.layers if layer.id == key), None)


class Editor(QObject):
    documentChanged = Signal()
    selectionChanged = Signal()
    busyChanged = Signal()
    failed = Signal(str)

    def __init__(self, assets: Path, parent: QObject) -> None:
        super().__init__(parent)
        self._assets = assets
        self.state = State(Document(layers=()))
        self._base = self.state.document
        self._undo: list[State] = []
        self._redo: list[State] = []
        self._gesture: State | None = None
        self._last_edit = ("", 0.0)
        self._busy = False
        self.frozen = False
        self._ready = False

    @Property(bool, notify=busyChanged)
    def busy(self) -> bool:
        return self._busy or self.frozen

    @property
    def editable(self) -> bool:
        return self._ready and not self._busy and not self.frozen

    def _record(self, layer: Layer) -> dict[str, Any]:
        row = layer.to_record()
        if layer.kind == "image":
            path = asset_path(layer.source) or self._assets / layer.source
            row["source"] = QUrl.fromLocalFile(str(path)).toString()
        return row

    def records(self, document: Document) -> list[dict[str, Any]]:
        return [self._record(layer) for layer in document.layers]

    @Property(list, notify=documentChanged)
    def layers(self) -> list[dict[str, Any]]:
        return self.records(self.state.document)

    @Property(str, notify=selectionChanged)
    def selection(self) -> str:
        return self.state.selection

    @Property(dict, notify=selectionChanged)
    def selected(self) -> dict[str, Any]:
        layer = self.state.layer(self.state.selection)
        return self._record(layer) if layer else {}

    @Property(str, notify=documentChanged)
    def color(self) -> str:
        return self.state.document.color

    @Property(bool, notify=documentChanged)
    def dirty(self) -> bool:
        return self.state.document != self._base

    @Property(bool, notify=documentChanged)
    def canUndo(self) -> bool:
        return bool(self._undo)

    @Property(bool, notify=documentChanged)
    def canRedo(self) -> bool:
        return bool(self._redo)

    @Property(str, notify=documentChanged)
    def missingFonts(self) -> str:
        families = dict.fromkeys(
            layer.font_family for layer in self.state.document.layers if layer.kind == "text"
        )
        return ", ".join(name for name in families if not QFontDatabase.hasFamily(name))

    def _publish(self, state: State) -> None:
        self.state = state
        self.documentChanged.emit()
        self.selectionChanged.emit()

    def reset(self, document: Document) -> None:
        self._base = document
        self._undo.clear()
        self._redo.clear()
        self._gesture = None
        self._last_edit = ("", 0.0)
        key = next((layer.id for layer in document.layers if layer.visible and not layer.locked), "")
        self._publish(State(document, key))

    def _remember(self, before: State, group: str = "") -> None:
        now = monotonic()
        if not group or self._last_edit[0] != group or now - self._last_edit[1] > 0.75:
            self._undo.append(before)
            del self._undo[:-100]
        self._last_edit = (group, now)
        self._redo.clear()

    def _commit(self, state: State, group: str = "") -> None:
        if state == self.state:
            return
        if not self._gesture:
            self._remember(self.state, group)
        self._publish(state)

    def _layers(self, layers: list[Layer], key: str, group: str = "") -> None:
        self._commit(State(replace(self.state.document, layers=tuple(layers)), key), group)

    @Slot(str)
    def pick(self, key: str) -> None:
        if not self.editable or key == self.state.selection or (key and not self.state.layer(key)):
            return
        self.endGesture()
        self._last_edit = ("", 0.0)
        self.state = replace(self.state, selection=key)
        self.selectionChanged.emit()

    @Slot()
    def beginGesture(self) -> None:
        if self.editable and not self._gesture:
            self._gesture = self.state

    @Slot()
    def endGesture(self) -> None:
        before, self._gesture = self._gesture, None
        if before and before.document != self.state.document:
            self._remember(before)
            self.documentChanged.emit()

    @Slot()
    def cancelGesture(self) -> None:
        before, self._gesture = self._gesture, None
        if before and before != self.state:
            self._publish(before)

    def _travel(self, source: list[State], target: list[State]) -> None:
        if self.editable and source and not self._gesture:
            target.append(self.state)
            self._last_edit = ("", 0.0)
            self._publish(source.pop())

    @Slot()
    def undo(self) -> None:
        self._travel(self._undo, self._redo)

    @Slot()
    def redo(self) -> None:
        self._travel(self._redo, self._undo)

    @Slot(str)
    def setColor(self, color: str) -> None:
        if self.editable and QColor.isValidColorName(color):
            color = QColor(color).name(QColor.NameFormat.HexArgb)
            self._commit(replace(self.state, document=replace(self.state.document, color=color)), "base")

    @Slot("QVariantMap")
    def updateLayer(self, patch: dict[str, Any]) -> None:
        if patch.keys() & {"id", "source", "kind", "locked", "visible", "name"}:
            return
        self._update(self.state.selection, patch, group=True)

    def _update(self, key: str, patch: dict[str, Any], *, group: bool = False) -> None:
        if not self.editable or not (layer := self.state.layer(key)):
            return
        if layer.locked and patch.keys() - {"visible", "locked", "name"}:
            return
        try:
            updated = Layer.from_record(layer.to_record() | patch)
        except (ValueError, TypeError):
            self.failed.emit("invalid")
            return
        rows = [updated if item.id == key else item for item in self.state.document.layers]
        self._layers(rows, self.state.selection, key + ":" + ",".join(sorted(patch)) if group else "")

    @Slot(str, bool)
    def setVisible(self, key: str, visible: bool) -> None:
        self._update(key, {"visible": visible})

    @Slot(str, bool)
    def setLocked(self, key: str, locked: bool) -> None:
        self._update(key, {"locked": locked})

    @Slot(str, str)
    def renameLayer(self, key: str, name: str) -> None:
        if name.strip():
            self._update(key, {"name": name.strip()})

    @Slot(str, int)
    def moveLayer(self, key: str, index: int) -> None:
        rows = list(self.state.document.layers)
        if self.editable and (layer := self.state.layer(key)) and not layer.locked and 0 <= index < len(rows):
            rows.remove(layer)
            rows.insert(index, layer)
            self._layers(rows, key)

    @Slot(str)
    def removeLayer(self, key: str) -> None:
        if self.editable and (layer := self.state.layer(key)) and not layer.locked:
            rows = list(self.state.document.layers)
            index = rows.index(layer)
            rows.remove(layer)
            selected = self.state.selection
            if key == selected:
                selected = rows[min(index, len(rows) - 1)].id if rows else ""
            self._layers(rows, selected)

    def _add(self, layer: Layer, index: int = 0) -> None:
        if not self.editable:
            return
        rows = list(self.state.document.layers)
        if len(rows) >= MAX_LAYERS:
            self.failed.emit("limit")
            return
        rows.insert(index, layer)
        self._layers(rows, layer.id)

    @Slot(str)
    def duplicateLayer(self, key: str) -> None:
        if layer := self.state.layer(key):
            self._add(replace(layer, id=uuid4().hex, locked=False), self.state.document.layers.index(layer))

    @Slot()
    def addText(self) -> None:
        label = QCoreApplication.translate("Compositions", "Text")
        self._add(
            Layer(
                uuid4().hex,
                "text",
                label,
                text=label,
                x=0.25,
                y=0.43,
                width=0.5,
                font_size=0.08,
                alignment="center",
            )
        )

    def apply_image(self, source: str, key: str) -> None:
        if key:
            self._update(key, {"source": source, "zoom": 1.0, "offset_x": 0.0, "offset_y": 0.0})
        else:
            self._add(
                Layer(
                    uuid4().hex,
                    "image",
                    QCoreApplication.translate("Compositions", "Image"),
                    source=source,
                    x=0.2,
                    y=0.2,
                    width=0.6,
                    height=0.6,
                    fit="contain",
                )
            )
