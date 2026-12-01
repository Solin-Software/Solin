"""Widget-free presentation adapter for the public talk theme editor."""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable, Iterable
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import (
    QBuffer, QByteArray, QCoreApplication, QIODevice, QMetaObject, QObject, Property, QRunnable,
    QSaveFile, QSize, Qt, QThreadPool, QTimer, QUrl, Signal, Slot,
)
from PySide6.QtGui import QFontDatabase
from PySide6.QtQuick import QQuickItem, QQuickItemGrabResult

from solin.core.foundation.resources import application_asset_path
from solin.core.foundation.runtime_paths import ProfilePaths
from solin.core.projection.result import ProjectionResult, ProjectionResultStatus
from solin.core.talk_theme.models import (
    MAX_TEXT_LAYERS, MAX_USER_PRESETS, Background, TalkThemeLibrary, TalkThemePreset,
    TextLayer, ThemeDocument, new_identity, utc_now_iso,
)
from solin.core.talk_theme.presets import (
    DEFAULT_CONGREGATION_TEXT, DEFAULT_SPEAKER_TEXT, DEFAULT_TALK_TITLE, builtin_presets,
)
from solin.core.talk_theme.render_target import ThemeRenderTarget, resolve_theme_render_target
from solin.core.talk_theme.repository import (
    TalkThemeAssetError, TalkThemeAssetErrorCode, TalkThemeAssetStore, TalkThemeRepository,
)
from solin.core.talk_theme.settings import CustomColorSettings, OutputAspectSettings, merge_custom_colors

if TYPE_CHECKING:
    from solin.desktop.image_projection import ImageProjection

log = logging.getLogger(__name__)

ProjectTheme = Callable[[str, bytes, dict[str, str]], ProjectionResult]
ProjectionWindows = Callable[[], Iterable[object]]

_HISTORY_LIMIT = 64
_RENDER_TIMEOUT_MS = 5000
_LAYER_FIELDS = frozenset({
    "name", "text", "x", "y", "width", "font_size", "font_family", "font_weight", "color",
    "alignment", "visible", "letter_spacing", "line_height",
})
_BACKGROUND_FIELDS = frozenset({
    "base_color", "fill_mode", "overlay_color", "overlay_opacity", "blur", "zoom", "norm_x",
    "norm_y",
})


def _tr(source: str) -> str:
    return QCoreApplication.translate("TalkThemeBridge", source)


def _output_tr(source: str) -> str:
    return QCoreApplication.translate("TalkThemeEditorWidget", source)


def _localize_builtin(document: ThemeDocument) -> ThemeDocument:
    translate = QCoreApplication.translate
    samples = {
        "label": ("PUBLIC TALK", translate("MeetingSections", "PUBLIC TALK"),
                  "Public talk", translate("TalkThemePresets", "Public talk")),
        "title": (DEFAULT_TALK_TITLE, translate("TalkThemePresets", "Imitate Jehovah's mercy"),
                  "Title", translate("TalkThemeEditorView", "Talk title")),
        "speaker": (DEFAULT_SPEAKER_TEXT, translate("TalkThemePresets", "Name"),
                    "Speaker", translate("TalkThemeEditorView", "Speaker")),
        "congregation": (
            DEFAULT_CONGREGATION_TEXT, translate("TalkThemePresets", "Congregation"),
            "Congregation", translate("TalkThemeEditorView", "Congregation"),
        ),
    }
    layers = []
    for layer in document.layers:
        sample = samples.get(layer.template_key)
        if sample and layer.text == sample[0]:
            layer = replace(layer, text=sample[1], name=sample[3] if layer.name == sample[2] else layer.name)
        layers.append(layer)
    return replace(document, layers=tuple(layers))


class _ImportSignals(QObject):
    finished = Signal(str, str)


class _ImportImage(QRunnable):
    def __init__(self, store: TalkThemeAssetStore, path: str) -> None:
        super().__init__()
        self.signals = _ImportSignals()
        self.store = store
        self.path = path

    def run(self) -> None:
        try:
            path = self.store.import_image(self.path)
        except TalkThemeAssetError as error:
            self.signals.finished.emit("", error.code.value)
        except OSError:
            log.exception("Could not import talk theme image")
            self.signals.finished.emit("", "")
        else:
            self.signals.finished.emit(path.name, "")


class ThemeSession(QObject):
    """Own one profile's working composition and serialize explicit preset writes."""

    changed = Signal()
    presetsChanged = Signal()
    layersChanged = Signal()
    backgroundChanged = Signal()
    colorsChanged = Signal()
    importChanged = Signal()
    projectionChanged = Signal()
    outputChanged = Signal()
    renderChanged = Signal()
    statusChanged = Signal()

    def __init__(
        self,
        repository: TalkThemeRepository,
        asset_store: TalkThemeAssetStore,
        output_settings: OutputAspectSettings,
        *,
        color_settings: CustomColorSettings | None = None,
        project: ProjectTheme | None = None,
        projection_windows: ProjectionWindows = tuple,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._repository = repository
        self._assets = asset_store
        self._output_settings = output_settings
        self._color_settings = color_settings
        self._project = project
        self._projection_command: ImageProjection | None = None
        self._projection_connection: QMetaObject.Connection | None = None
        self._projection_windows = projection_windows
        self._follow_output = output_settings.follow_output_aspect()
        self._target = self._resolve_target()
        self._library = repository.load()
        self._builtins = builtin_presets()
        self._active = self._library.last_saved_preset_id
        self._document = self._library.document
        if not self._active and self._document == self._builtins[0].document:
            self._active = self._builtins[0].id
            self._document = _localize_builtin(self._document)
        self._baseline = self._document
        self._undo: list[ThemeDocument] = []
        self._redo: list[ThemeDocument] = []
        self._typing_layer = ""
        self._status = ""
        self._import_task: _ImportImage | None = None
        self._grab: QQuickItemGrabResult | None = None
        self._capturing_projection = False
        self._render_timeout = QTimer(self, singleShot=True, interval=_RENDER_TIMEOUT_MS)
        self._render_timeout.timeout.connect(self._render_timed_out)

    @Property("QVariantList", notify=presetsChanged)  # type: ignore[arg-type]
    def presets(self) -> list[dict[str, object]]:
        return [
            {"id": preset.id, "name": _tr(preset.name) if builtin else preset.name, "builtin": builtin}
            for builtin, group in ((True, self._builtins), (False, self._library.user_presets))
            for preset in group
        ]

    @Property(str, notify=changed)
    def activePreset(self) -> str:
        return self._active

    @Property("QVariantList", notify=layersChanged)  # type: ignore[arg-type]
    def layers(self) -> list[dict[str, object]]:
        return [layer.to_record() for layer in self._document.layers]

    @Property("QVariantMap", notify=backgroundChanged)  # type: ignore[arg-type]
    def background(self) -> dict[str, object]:
        background = self._document.background
        path = self._background_path(background)
        return {**background.to_record(), "url": QUrl.fromLocalFile(str(path)) if path else QUrl()}

    @Property("QStringList", notify=colorsChanged)  # type: ignore[arg-type]
    def customColors(self) -> list[str]:
        return list(self._color_settings.custom_colors()) if self._color_settings else []

    @Property("QStringList", constant=True)  # type: ignore[arg-type]
    def fontFamilies(self) -> list[str]:
        return QFontDatabase.families()

    @Property(bool, notify=changed)
    def canSave(self) -> bool:
        return self.dirty and self.canDeletePreset

    @Property(bool, notify=changed)
    def canDeletePreset(self) -> bool:
        return self._user_preset(self._active) is not None

    @Property(bool, notify=changed)
    def dirty(self) -> bool:
        return (self._document.layers, self._document.background) != (
            self._baseline.layers, self._baseline.background,
        )

    @Property(bool, notify=changed)
    def canUndo(self) -> bool:
        return bool(self._undo)

    @Property(bool, notify=changed)
    def canRedo(self) -> bool:
        return bool(self._redo)

    @Property(bool, notify=changed)
    def canAddLayer(self) -> bool:
        return len(self._document.layers) < MAX_TEXT_LAYERS

    @Property(bool, notify=importChanged)
    def importing(self) -> bool:
        return self._import_task is not None

    @Property(bool, notify=outputChanged)
    def followOutputAspect(self) -> bool:
        return self._follow_output

    @Property(QSize, notify=outputChanged)
    def outputSize(self) -> QSize:
        return QSize(self._target.width, self._target.height)

    @Property(bool, constant=True)
    def canProject(self) -> bool:
        return self._project is not None

    @Property(str, notify=projectionChanged)
    def projectionState(self) -> str:
        return self._projection_command.state if self._projection_command is not None else "idle"

    @Property(str, notify=projectionChanged)
    def projectionErrorCode(self) -> str:
        return self._projection_command.errorCode if self._projection_command is not None else ""

    @Property(bool, notify=projectionChanged)
    def projectionActive(self) -> bool:
        return self._projection_command is not None and self._projection_command.active

    def set_projection_command(self, command: ImageProjection | None) -> None:
        """Bind the borrowed Program command after the composer acquires it on demand."""
        if command is self._projection_command:
            return
        if self._projection_connection is not None:
            QObject.disconnect(self._projection_connection)
        self._projection_command = command
        self._projection_connection = command.stateChanged.connect(self.projectionChanged) if command is not None else None
        self.projectionChanged.emit()

    @Slot()
    def stopProjection(self) -> None:
        if self._capturing_projection:
            self.cancelRender()
        if self._projection_command is not None:
            self._projection_command.stop()

    @Property(bool, notify=renderChanged)
    def rendering(self) -> bool:
        return self._grab is not None

    @Property(str, notify=statusChanged)
    def status(self) -> str:
        return self._status

    @Slot(str)
    def selectPreset(self, preset_id: str) -> None:
        if self.importing or self.rendering or preset_id == self._active:
            return
        preset = self._user_preset(preset_id)
        if preset is not None:
            self._activate(preset.id, preset.document)
            return
        preset = next((item for item in self._builtins if item.id == preset_id), None)
        if preset is not None:
            self._activate(preset.id, _localize_builtin(preset.document))

    @Slot(str, result=bool)
    def saveAs(self, name: str) -> bool:
        if self.importing or self.rendering:
            return False
        name = name.strip()[:120]
        library = self._library
        if not name:
            return self._fail(_tr("Enter a name for the preset."))
        if any(item.name.casefold() == name.casefold() for item in library.user_presets):
            return self._fail(_tr("A preset with this name already exists."))
        if len(library.user_presets) >= MAX_USER_PRESETS:
            return self._fail(_tr("The maximum number of presets has been reached."))
        preset = TalkThemePreset(id=new_identity(), name=name, document=self._document,
                                created_at=utc_now_iso(), updated_at=utc_now_iso())
        candidate = replace(library, user_presets=(*library.user_presets, preset),
                            last_saved_preset_id=preset.id)
        return self._save_preset(candidate, preset.id)

    @Slot(result=bool)
    def save(self) -> bool:
        if not self.canSave or self.importing or self.rendering:
            return False
        updated = tuple(
            replace(item, document=self._document, updated_at=utc_now_iso())
            if item.id == self._active else item
            for item in self._library.user_presets
        )
        candidate = replace(self._library, user_presets=updated, last_saved_preset_id=self._active)
        return self._save_preset(candidate, self._active)

    @Slot(result=bool)
    def deletePreset(self) -> bool:
        if not self.canDeletePreset or self.importing or self.rendering:
            return False
        remaining = tuple(item for item in self._library.user_presets if item.id != self._active)
        last_saved = self._library.last_saved_preset_id
        candidate = replace(self._library, user_presets=remaining,
                            last_saved_preset_id="" if last_saved == self._active else last_saved)
        if not self._persist(candidate):
            return False
        replacement = self._builtins[0]
        self._activate(replacement.id, _localize_builtin(replacement.document))
        self.presetsChanged.emit()
        self._prune_assets()
        return True

    @Slot(result=str)
    def addLayer(self) -> str:
        if not self.canAddLayer or self.rendering or self.importing:
            return ""
        names = {layer.name for layer in self._document.layers}
        name = next(
            candidate for number in range(1, MAX_TEXT_LAYERS + 1)
            if (candidate := _tr("Text %1").replace("%1", str(number))) not in names
        )
        layer = TextLayer(id=new_identity(), name=name, text="", x=0.25, y=0.44, width=0.5,
                          font_size=0.06, alignment="center")
        self._edit(replace(self._document, layers=(layer, *self._document.layers)))
        return layer.id

    @Slot(str, "QVariantMap")
    def editLayer(self, layer_id: str, values: dict[str, Any]) -> None:
        self._edit_layer(layer_id, values)

    @Slot(str, str)
    def editLayerText(self, layer_id: str, text: str) -> None:
        self._edit_layer(layer_id, {"text": text}, typing_layer=layer_id)

    @Slot()
    def finishTyping(self) -> None:
        self._typing_layer = ""

    def _edit_layer(
        self, layer_id: str, values: dict[str, Any], *, typing_layer: str = "",
    ) -> None:
        layer = next((item for item in self._document.layers if item.id == layer_id), None)
        if layer is None:
            return
        updates = {key: value for key, value in values.items() if key in _LAYER_FIELDS}
        if not updates:
            return
        if "name" in updates and not str(updates["name"]).strip():
            updates.pop("name")
        normalized = TextLayer.from_record({**layer.to_record(), **updates})
        # Existing compositions may position a layer slightly outside the canvas.
        # Only explicitly edited fields take the normalized value.
        changes = {key: getattr(normalized, key) for key in updates}
        if changes.keys() & {"x", "y", "width", "font_size"}:
            changes.update(snap_x="", snap_y="")
        self._edit(replace(self._document, layers=tuple(
            replace(item, **changes) if item.id == layer_id else item for item in self._document.layers
        )), typing_layer=typing_layer)

    @Slot(str)
    def deleteLayer(self, layer_id: str) -> None:
        layers = tuple(item for item in self._document.layers if item.id != layer_id)
        if len(layers) == len(self._document.layers):
            return
        prefix = f"{layer_id}:"
        self._edit(replace(self._document, layers=tuple(
            replace(item, snap_x="" if item.snap_x.startswith(prefix) else item.snap_x,
                    snap_y="" if item.snap_y.startswith(prefix) else item.snap_y)
            for item in layers
        )))

    @Slot(str, int)
    def moveLayer(self, layer_id: str, offset: int) -> None:
        layers = list(self._document.layers)
        index = next((index for index, item in enumerate(layers) if item.id == layer_id), -1)
        target = index + offset
        if index >= 0 and 0 <= target < len(layers) and target != index:
            layers.insert(target, layers.pop(index))
            self._edit(replace(self._document, layers=tuple(layers)))

    @Slot("QVariantMap")
    def editBackground(self, values: dict[str, Any]) -> None:
        updates = {key: value for key, value in values.items() if key in _BACKGROUND_FIELDS}
        background = Background.from_record({**self._document.background.to_record(), **updates})
        self._edit(replace(self._document, background=background))

    @Slot()
    def removeImage(self) -> None:
        background = replace(self._document.background, kind="none", source="")
        self._edit(replace(self._document, background=background))

    @Slot()
    def restoreBackground(self) -> None:
        self._edit(replace(self._document, background=self._baseline.background))

    @Slot(QUrl)
    def importImage(self, source: QUrl) -> None:
        if self.importing or self.rendering:
            return
        if not source.isLocalFile():
            self._fail(_tr("The selected image could not be opened."))
            return
        task = _ImportImage(self._assets, source.toLocalFile())
        task.signals.finished.connect(self._finish_import, Qt.ConnectionType.QueuedConnection)
        self._import_task = task
        self._set_status(_tr("Importing image…"))
        self.importChanged.emit()
        QThreadPool.globalInstance().start(task)

    @Slot(str, str)
    def _finish_import(self, name: str, error: str) -> None:
        self._import_task = None
        if not name:
            messages = {
                TalkThemeAssetErrorCode.UNSUPPORTED_FORMAT: _tr("This image format is not supported."),
                TalkThemeAssetErrorCode.ANIMATED_IMAGE: _tr("Animated images are not supported."),
                TalkThemeAssetErrorCode.OPEN_FAILED: _tr("The selected image could not be opened."),
                TalkThemeAssetErrorCode.INVALID_DIMENSIONS: _tr("The selected image has invalid dimensions."),
            }
            self._fail(messages.get(error, _tr("The selected image could not be imported.")))
            self.importChanged.emit()
            return
        background = replace(self._document.background, kind="asset", source=name,
                             norm_x=0, norm_y=0, zoom=1)
        if not self._edit(replace(self._document, background=background)):
            self.backgroundChanged.emit()
            self._set_status("")
        self.importChanged.emit()

    @Slot(str)
    def rememberColor(self, color: str) -> None:
        if self._color_settings is not None:
            current = self._color_settings.custom_colors()
            merged = merge_custom_colors(current, [color])
            if merged != current:
                try:
                    self._color_settings.set_custom_colors(merged)
                except OSError:
                    log.exception("Could not save talk theme colors")
                    self._fail(QCoreApplication.translate("TimerBridge", "Could not save changes. Try again."))
                    return
                self.colorsChanged.emit()

    @Slot()
    def undo(self) -> None:
        if self._undo and not self.rendering and not self.importing:
            self.finishTyping()
            self._redo.append(self._document)
            self._replace_document(self._undo.pop())

    @Slot()
    def redo(self) -> None:
        if self._redo and not self.rendering and not self.importing:
            self.finishTyping()
            self._undo.append(self._document)
            self._replace_document(self._redo.pop())

    @Slot(bool)
    def setFollowOutputAspect(self, enabled: bool) -> None:
        if self.rendering or enabled == self._follow_output:
            return
        try:
            self._output_settings.set_follow_output_aspect(enabled)
        except OSError:
            log.exception("Could not save talk theme output preferences")
            self._fail(QCoreApplication.translate("TimerBridge", "Could not save changes. Try again."))
            self.outputChanged.emit()
            return
        self._follow_output = enabled
        self._target = self._resolve_target()
        self.outputChanged.emit()

    @Slot()
    def refreshOutput(self) -> None:
        """Call when the active projection window or screen changes."""
        if not self.rendering and (target := self._resolve_target()) != self._target:
            self._target = target
            self.outputChanged.emit()

    @Slot()
    def retranslate(self) -> None:
        """Retranslate labels and untouched built-in samples, preserving entered text."""
        preset = next((item for item in self._builtins if item.id == self._active), None)
        if not self.dirty and not self.rendering and preset is not None:
            self._baseline = _localize_builtin(preset.document)
            self._replace_document(self._baseline)
        self._set_status("")
        self.presetsChanged.emit()

    @Slot(QObject, QUrl)
    def exportImage(self, canvas: QObject, destination: QUrl) -> None:
        if not destination.isLocalFile():
            self._fail(_output_tr("The image could not be exported."))
            return
        path = Path(destination.toLocalFile())
        self._request_render(canvas, path if path.suffix.lower() == ".png" else Path(f"{path}.png"))

    @Slot(QObject)
    def projectImage(self, canvas: QObject) -> None:
        if self._project is not None:
            self._request_render(canvas, None)

    @Slot()
    def cancelRender(self) -> None:
        if self._grab is not None:
            self._clear_render()
            self._set_status("")
            self.refreshOutput()

    def _request_render(self, canvas: QObject, path: Path | None) -> None:
        if self.rendering or self.importing:
            return
        target = self._target
        window = canvas.window() if isinstance(canvas, QQuickItem) else None
        if window is None or not canvas.property("renderReady"):
            self._fail(_output_tr("The talk-theme image could not be prepared."))
            return
        dpr = window.devicePixelRatio()
        size = QSize(max(1, round(target.width / dpr)), max(1, round(target.height / dpr)))
        try:
            grab = canvas.grabToImage(size)
        except RuntimeError:
            grab = None
        if not grab:
            self._fail(_output_tr("The talk-theme image could not be prepared."))
            return
        self._grab = grab
        self._capturing_projection = path is None
        grab.ready.connect(lambda: self._finish_render(grab, path, target))
        self._render_timeout.start()
        self._set_status(_tr("Preparing image…"))
        self.renderChanged.emit()

    def _finish_render(
        self, grab: QQuickItemGrabResult, path: Path | None, target: ThemeRenderTarget,
    ) -> None:
        if self._grab is not grab:
            return
        try:
            image = grab.image()
            if image.isNull():
                self._fail(_output_tr("The final talk-theme image is incomplete."))
                return
            image.setDevicePixelRatio(1)
            size = QSize(target.width, target.height)
            if image.size() != size:
                image = image.scaled(size, Qt.AspectRatioMode.IgnoreAspectRatio,
                                     Qt.TransformationMode.SmoothTransformation)
            if image.isNull():
                self._fail(_output_tr("The final talk-theme image is incomplete."))
                return
            if path is not None:
                output = QSaveFile(str(path))
                if not output.open(QIODevice.OpenModeFlag.WriteOnly) or not image.save(output, "PNG"):
                    output.cancelWriting()
                    self._fail(_output_tr("The image could not be exported."))
                elif not output.commit():
                    self._fail(_output_tr("The image could not be exported."))
                else:
                    self._set_status(path.name)
                return
            data = QByteArray()
            buffer = QBuffer(data)
            if not buffer.open(QIODevice.OpenModeFlag.WriteOnly) or not image.save(buffer, "PNG"):
                self._fail(_output_tr("The talk-theme image could not be encoded."))
                return
            self._deliver_projection(bytes(data))
        finally:
            self._clear_render()
            self.refreshOutput()

    def _deliver_projection(self, data: bytes) -> None:
        project = self._project
        if project is None:
            return
        layer = next((item for item in self._document.layers
                      if item.template_key == "title" and item.visible and item.text.strip()), None)
        title = " ".join(layer.text.split()) if layer else _tr("Talk theme")
        try:
            result = project(title, data, {
                "generated_kind": "talk_theme",
                "fingerprint": hashlib.sha256(data).hexdigest(),
            })
        except Exception:  # noqa: BLE001 - external projection handler boundary
            log.exception("Could not project generated talk theme")
            self._fail(_tr("The talk theme could not be projected."))
            return
        if result.accepted:
            self._set_status(
                "" if self._projection_command is not None
                else QCoreApplication.translate("ProjectionBar", "Projected image")
            )
        elif result.status == ProjectionResultStatus.BLOCKED:
            self._fail(result.message or _tr("Projection is currently protected."))
        else:
            self._fail(result.message or _tr("The talk theme could not be projected."))

    def _render_timed_out(self) -> None:
        self._clear_render()
        self._fail(_output_tr("Preparing the image timed out."))
        self.refreshOutput()

    def _clear_render(self) -> None:
        self._render_timeout.stop()
        grab, self._grab = self._grab, None
        self._capturing_projection = False
        if grab is not None:
            grab.ready.disconnect()
        self.renderChanged.emit()

    def _resolve_target(self) -> ThemeRenderTarget:
        return resolve_theme_render_target(self._projection_windows(), follow_output=self._follow_output)

    def _user_preset(self, preset_id: str) -> TalkThemePreset | None:
        return next((item for item in self._library.user_presets if item.id == preset_id), None)

    def _activate(self, preset_id: str, document: ThemeDocument) -> None:
        self._active = preset_id
        self._baseline = document
        self._undo.clear()
        self._redo.clear()
        self.finishTyping()
        self._set_status("")
        self._replace_document(document)

    def _replace_document(self, document: ThemeDocument) -> None:
        previous, self._document = self._document, document
        if previous.layers != document.layers:
            self.layersChanged.emit()
        if previous.background != document.background:
            self.backgroundChanged.emit()
        self.changed.emit()

    def _edit(self, document: ThemeDocument, *, typing_layer: str = "") -> bool:
        if self.rendering or self.importing or document == self._document:
            return False
        if not typing_layer or typing_layer != self._typing_layer:
            self._undo.append(self._document)
            if len(self._undo) > _HISTORY_LIMIT:
                del self._undo[0]
        self._typing_layer = typing_layer
        self._redo.clear()
        self._set_status("")
        self._replace_document(replace(document, updated_at=utc_now_iso()))
        return True

    def _persist(self, candidate: TalkThemeLibrary) -> bool:
        try:
            self._repository.save(candidate)
        except (OSError, ValueError):
            log.exception("Could not save talk theme presets")
            return self._fail(_tr("The preset could not be saved."))
        self._library = candidate
        return True

    def _save_preset(self, candidate: TalkThemeLibrary, preset_id: str) -> bool:
        if not self._persist(candidate):
            return False
        self._active = preset_id
        self._baseline = self._document
        self.finishTyping()
        self.presetsChanged.emit()
        self.changed.emit()
        self._set_status("")
        self._prune_assets()
        return True

    def _prune_assets(self) -> None:
        documents = (self._document, *self._undo, *self._redo,
                     *(item.document for item in self._library.user_presets))
        try:
            self._assets.prune_unreferenced({
                document.background.source for document in documents if document.background.kind == "asset"
            })
        except OSError:
            log.exception("Could not prune unused talk theme images")

    def _background_path(self, background: Background) -> Path | None:
        if background.kind == "asset":
            return self._assets.resolve(background.source)
        if background.kind == "builtin":
            path = application_asset_path(Path(background.source).name)
            return path if path.is_file() else None
        return None

    def _set_status(self, message: str) -> None:
        if message != self._status:
            self._status = message
            self.statusChanged.emit()

    def _fail(self, message: str) -> bool:
        self._set_status(message)
        return False


def create_theme_session(
    profile_paths: ProfilePaths,
    *,
    output_settings: OutputAspectSettings,
    color_settings: CustomColorSettings | None = None,
    project: ProjectTheme | None = None,
    projection_windows: ProjectionWindows = tuple,
    parent: QObject | None = None,
) -> ThemeSession:
    """Use the same profile format as the original desktop, with caller-owned lifetime."""
    return ThemeSession(
        TalkThemeRepository(profile_paths.talk_theme_file),
        TalkThemeAssetStore(profile_paths.talk_theme_assets_dir),
        output_settings,
        color_settings=color_settings,
        project=project,
        projection_windows=projection_windows,
        parent=parent,
    )
