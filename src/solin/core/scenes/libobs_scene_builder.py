"""Build a libobs scene graph from a ``SceneDocument`` record.

Translates the document's scenes and layers into ``obs_scene`` objects, applies
their geometry, and routes the active program onto a global output channel.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from itertools import chain
from threading import RLock, Thread
import time
from urllib.parse import quote, urlsplit, urlunsplit
from typing import Any, Protocol

from solin.core.media.camera_identity import local_camera_device_key
from solin.core.scenes.model import DEFAULT_LAYER_FIT_MODE, BusId, Crop, NormalizedRect
from solin.core.scenes.engine import SceneSourcePreview
from solin.core.scenes.libobs_scene_morph import (
    MERGE_TRANSITION_KIND,
    LibobsSceneMorph,
    MorphRole,
    plan_scene_morph,
)
from solin.core.scenes.libobs_transitions import (
    FALLBACK_TRANSITION_KIND,
    TRANSITION_SOURCE_IDS,
    LibobsTransitionPool,
)

log = logging.getLogger(__name__)

# Neutral-gray placeholder for sources whose real pixels aren't wired yet.
_PLACEHOLDER_COLOR = 0xFF404040
_MORPH_TICK_SECONDS = 1 / 60


class _SceneTransition(Protocol):
    def set_source(self, source: object) -> None: ...

    def set_size(self, width: int, height: int) -> None: ...

    def start(self, destination: object, duration_ms: int) -> bool: ...

    def clear(self) -> None: ...


@dataclass(frozen=True)
class PreparedContentPresentation:
    scenes: dict[str, Any]
    commit: Callable[[], None]
    changes_graph: bool = True

    def scene_source(self, scene_id: str) -> Any | None:
        scene = self.scenes.get(scene_id)
        return scene.as_source() if scene is not None else None


@dataclass(slots=True, eq=False)
class _RetiredPresentation:
    scenes: dict[str, Any]
    content_sources: tuple[Any, ...]
    layers: dict[str, list[dict[str, Any]]]


@dataclass(slots=True)
class _MediaPreview:
    scene: Any
    item: Any
    source: Any
    media_source: Any
    release_showing: Callable[[], None]
    viewport: tuple[int, int] = (0, 0)


def _parse_color(hex_color: str) -> int:
    """Parse ``#RRGGBB`` into libobs' color_source uint32 (0xAABBGGRR)."""
    text = hex_color.lstrip("#")
    if len(text) >= 6:
        try:
            red = int(text[0:2], 16)
            green = int(text[2:4], 16)
            blue = int(text[4:6], 16)
        except ValueError:
            return _PLACEHOLDER_COLOR
        return 0xFF000000 | (blue << 16) | (green << 8) | red
    return _PLACEHOLDER_COLOR


def _rtsp_ffmpeg_options(config: dict) -> str:
    """The camera's transport and network buffer, as ffmpeg_source options.

    Without ``rtsp_transport`` FFmpeg tries UDP first, and over Wi-Fi a
    high-resolution stream loses enough RTP packets that no frame ever decodes.
    The network buffer is the RTP reorder window, which FFmpeg takes in µs.
    Request only video media sections; the shared source also disables audio
    mixers because MPEG-TS can carry audio inside a video section.
    """
    transport = "udp" if str(config.get("transport", "tcp")) == "udp" else "tcp"
    try:
        latency_ms = max(0, int(config.get("latency_ms", 200)))
    except (TypeError, ValueError):
        latency_ms = 200
    return (
        f"rtsp_transport={transport} max_delay={latency_ms * 1000} "
        "allowed_media_types=video"
    )


# libobs centres bounded content when no edge flag is set; there is no CENTER member.
_CENTER_ALIGNMENT = 0


def _bounds_type(ob: Any, fit_mode: str) -> Any:
    """Map the document's fit mode onto the libobs bounds type that expresses it."""
    kinds = {
        "contain": ob.BoundsType.SCALE_INNER,
        "cover": ob.BoundsType.SCALE_OUTER,
        "stretch": ob.BoundsType.STRETCH,
    }
    return kinds.get(str(fit_mode or "").strip().lower(), ob.BoundsType.SCALE_INNER)


def _layer_fit_mode(layer: dict) -> str:
    return str(layer.get("fit_mode") or DEFAULT_LAYER_FIT_MODE.value)


class LibobsSceneGraph:
    """Owns the libobs scenes/sources built for one hydrate snapshot."""

    def __init__(self, runtime: Any) -> None:
        self._runtime = runtime
        self._scenes: dict[str, Any] = {}
        self._editor_preview_scene: Any | None = None
        self._editor_preview_layer: tuple[str, str] | None = None
        self._media_preview: _MediaPreview | None = None
        # Private scenes showing one camera fitted to the frame, for preset stills.
        self._camera_stills: dict[str, Any] = {}
        self._document_record: dict = {}
        self._presentation_scene_ids: frozenset[str] = frozenset()
        self._sources: list[Any] = []
        # Scene items bound to the content slot, tracked so the content source can
        # be swapped live (BGRA frame source <-> libobs-decoded media) without a
        # full re-hydrate. Entries are shared with _layer_items so source swaps
        # always use the latest geometry and update the live editing target.
        self._content_items: list[dict[str, Any]] = []
        self._content_source: Any = None
        self._media_only_source: Any = None
        # Item records keyed by (scene_id, layer_id), so a layer's geometry can be
        # updated live (obs_sceneitem transform) without rebuilding the graph.
        self._layer_items: dict[tuple[str, str], Any] = {}
        self._scene_layers: dict[str, list[dict[str, Any]]] = {}
        self._retired_presentations: list[_RetiredPresentation] = []
        self._content_generation = 0
        # source id -> {"username", "password"}; never persisted, see hydrate().
        self._source_credentials: dict[str, Any] = {}
        # libobs crops in source pixels; the document crops in source fractions.
        # Recompute only cropped items before rendering when asynchronous sources
        # acquire/change dimensions. The lock keeps callbacks off released items.
        self._crop_lock = RLock()
        self._cropped_items: dict[int, tuple[Any, Crop, tuple[int, int]]] = {}
        self._crop_render_callback: Any | None = None
        self._program_channel: int | None = None
        # Program transition: a transition source sits on the program channel and
        # holds the active scene; scene switches animate through take().
        self._transition: _SceneTransition | None = None
        self._transitions = LibobsTransitionPool(runtime, "solin-transition")
        self._transition_kind: str | None = None
        self._active_scene_id: str | None = None
        self._active_scene_source: Any = None
        self._pending: dict[str, tuple[str, str, int, str]] = {}
        self._token_seq = 0
        # Merges in flight, per output. The ticker thread and the control thread
        # share them; rendering never touches this lock.
        self._morphs: dict[str, LibobsSceneMorph] = {}
        self._morph_lock = RLock()
        self._morph_thread: Thread | None = None
        self._morph_seq = 0
        self._stranded_morphs: list[LibobsSceneMorph] = []
        # Layers of the scenes a content Take is staging, until it commits.
        self._staged_scene_layers: dict[str, list[dict[str, Any]]] = {}

    def scene_uses_presentation_source(self, scene_id: str) -> bool:
        """Constant-time demand lookup, including visible nested scene layers."""
        return scene_id in self._presentation_scene_ids

    def _index_presentation_scenes(self) -> None:
        """Resolve dependencies once per graph generation, outside rendering."""
        definitions = {source["id"]: source for source in self._document_record.get("sources", ())}

        def visit(candidate: str, seen: set[str]) -> bool:
            if candidate in seen:
                return False
            seen.add(candidate)
            for record in self._scene_layers.get(candidate, ()):
                definition = definitions.get(record["layer"].get("source_id"), {})
                if not record["source_available"]:
                    continue
                if (
                    definition.get("type") == "solin_content"
                    and (definition.get("configuration") or {}).get("mode", "presentation")
                    == "presentation"
                ):
                    return True
                if record["referenced_scene_id"] and visit(record["referenced_scene_id"], seen):
                    return True
            return False

        self._presentation_scene_ids = frozenset(
            scene_id for scene_id in self._scenes if visit(scene_id, set())
        )

    @property
    def program_source(self) -> Any:
        return self._transition

    @property
    def scene_ids(self) -> tuple[str, ...]:
        return tuple(self._scenes)

    @property
    def content_source(self) -> Any | None:
        """The committed presentation, independent of frames awaiting a Take."""
        return self._content_source

    @property
    def media_only_source(self) -> Any | None:
        return self._media_only_source

    @property
    def media_preview_source(self) -> Any | None:
        preview = self._media_preview
        return preview.source if preview is not None else None

    def media_preview_source_for_viewport(self, width: int, height: int) -> Any | None:
        """Resolve the fixed scene in destination coordinates under the window guard.

        SCALE_INNER uses the media item's effective dimensions, including changes
        reported by libobs after the source has been published.
        """
        preview = self._media_preview
        if preview is None or width <= 0 or height <= 0:
            return None
        if preview.viewport != (width, height):
            ob = self._runtime.ob
            preview.item.set_transform(ob.TransformInfo(
                pos=(width / 2, height / 2),
                bounds=(width, height),
                bounds_type=int(ob.BoundsType.SCALE_INNER),
                bounds_alignment=_CENTER_ALIGNMENT,
                alignment=_CENTER_ALIGNMENT,
            ))
            preview.viewport = width, height
        return preview.source

    def set_media_preview_enabled(self, enabled: bool) -> None:
        """Bind the fixed preview to committed Solin Content under the window guard."""
        source = self._media_only_source if enabled else None
        previous = self._media_preview
        if previous is not None and previous.media_source is source:
            return
        replacement = None
        if source is not None:
            scene = self._runtime.ob.Scene.create_private("solin-media-preview")
            try:
                item = scene.add(source)
                preview_source = scene.as_source()
                release_showing = self._runtime.retain_source_showing(preview_source)
            except Exception:  # noqa: BLE001 - release the new media preview scene before re-raising
                scene.release()
                raise
            replacement = _MediaPreview(scene, item, preview_source, source, release_showing)
        self._media_preview = replacement
        if previous is not None:
            try:
                previous.release_showing()
            finally:
                previous.scene.release()

    @property
    def content_sources(self) -> tuple[Any, ...]:
        """Borrowed content references, including partially committed replacements."""
        with self._morph_lock:
            morphing = tuple(
                source for morph in self._morphs.values() for source in morph.content_sources
            )
        preview = self._media_preview
        return tuple(
            record["content_source"] for record in self._content_items
            if record["content_source"] is not None
        ) + ((self._content_source,) if self._content_source is not None else ()) + tuple(
            source for presentation in self._retired_presentations
            for source in presentation.content_sources
        ) + ((preview.media_source,) if preview is not None else ()) + morphing

    @property
    def active_scene_source(self) -> Any:
        return self._active_scene_source

    def collect_retired_scenes(self, borrowed_sources: tuple[Any, ...]) -> None:
        """Retain origins and borrowed previews until their native users retire."""
        def same_source(left, right):
            return getattr(left, "_ptr", left) == getattr(right, "_ptr", right)

        for presentation in tuple(self._retired_presentations):
            scenes = presentation.scenes
            views = [scene.as_source() for scene in scenes.values()]
            if any(
                source.showing or any(same_source(source, borrowed) for borrowed in borrowed_sources)
                for source in views
            ):
                continue
            for scene_id, scene in tuple(scenes.items()):
                with self._crop_lock:
                    for record in presentation.layers[scene_id]:
                        self._cropped_items.pop(id(record["item"]), None)
                    scene.release()
                    del scenes[scene_id]
                    del presentation.layers[scene_id]
            self._retired_presentations.remove(presentation)

    def scene_source(self, scene_id: str) -> Any | None:
        """Borrowed source of a built scene (for off-screen preview readback)."""
        scene = self._scenes.get(scene_id)
        return scene.as_source() if scene is not None else None

    def editor_scene_source(self, scene_id: str) -> Any | None:
        """Resolve the isolated full source only for its owning editor scene."""
        if (
            self._editor_preview_scene is not None
            and self._editor_preview_layer is not None
            and self._editor_preview_layer[0] == scene_id
        ):
            return self._editor_preview_scene.as_source()
        return self.scene_source(scene_id)

    @property
    def has_editor_source_preview(self) -> bool:
        return self._editor_preview_scene is not None

    def clear_editor_source_preview(self) -> None:
        """Release after callers detach readback and guard native window draws."""
        scene = self._editor_preview_scene
        if scene is not None:
            scene.release()
        self._editor_preview_scene = None
        self._editor_preview_layer = None

    def prepare_camera_still(self, camera_source_id: str) -> bool:
        """Build the private scene that shows one camera on its own, fitted.

        Runs on the control thread; the render callback only ever reads the
        cache through ``camera_still_source``. The camera's source is the shared
        runtime one, borrowed from any layer that shows it.
        """
        if camera_source_id in self._camera_stills:
            return True
        record = next(
            (
                candidate for candidate in self._layer_items.values()
                if str(candidate["layer"].get("source_id") or "") == camera_source_id
                and candidate["source_available"]
            ),
            None,
        )
        if record is None:
            return False
        candidate = None
        try:
            candidate = self._runtime.ob.Scene.create_private(
                f"solin-camera-still-{camera_source_id}"
            )
            item = candidate.add(record["item"].source)
            self._apply_item_geometry(
                item, {"fit_mode": "contain"}, self._runtime.video, self._runtime.ob,
            )
        except Exception:  # noqa: BLE001 - an unavailable camera must not break the graph
            if candidate is not None:
                candidate.release()
            log.warning("Could not build the camera still scene", exc_info=True)
            return False
        self._camera_stills[camera_source_id] = candidate
        return True

    def camera_still_source(self, camera_source_id: str) -> Any | None:
        scene = self._camera_stills.get(camera_source_id)
        return scene.as_source() if scene is not None else None

    def release_camera_still(self, camera_source_id: str) -> None:
        """Release after the feed rendering it has detached."""
        scene = self._camera_stills.pop(camera_source_id, None)
        if scene is not None:
            scene.release()

    def set_editor_source_preview(self, scene_id: str, layer_id: str | None) -> SceneSourcePreview:
        """Borrow a built item's source into one private, uncropped composition.

        The caller synchronizes all editor borrowers before replacing the scene.
        The source remains owned by the authored graph or its runtime provider.
        """
        if layer_id is None:
            self.clear_editor_source_preview()
            return SceneSourcePreview()
        key = (scene_id, layer_id)
        record = self._layer_items.get(key)
        if record is None:
            self.clear_editor_source_preview()
            return SceneSourcePreview(error_code="unknown_layer")
        candidate = None
        try:
            if not record["source_available"]:
                self.clear_editor_source_preview()
                return SceneSourcePreview(error_code="source_unavailable")
            source = record["item"].source
            dimensions = SceneSourcePreview(width=source.width, height=source.height)
            if dimensions.width == 0:
                self.clear_editor_source_preview()
                return SceneSourcePreview(error_code="source_unavailable")
            if self._editor_preview_scene is not None and self._editor_preview_layer == key:
                return dimensions
            candidate = self._create_fitted_preview_scene(
                "solin-editor-source-preview", source,
                {"fit_mode": "contain", "mirror_x": record["layer"].get("mirror_x", False),
                 "mirror_y": record["layer"].get("mirror_y", False)},
            )
            self.clear_editor_source_preview()
            self._editor_preview_scene = candidate
            self._editor_preview_layer = key
            return dimensions
        except Exception:  # noqa: BLE001 - unavailable native sources must not crash editing
            if candidate is not None:
                candidate.release()
            self.clear_editor_source_preview()
            log.warning("Could not build editor source preview", exc_info=True)
            return SceneSourcePreview(error_code="source_unavailable")

    def _create_fitted_preview_scene(self, name: str, source: Any, geometry: dict) -> Any:
        ob = self._runtime.ob
        scene = ob.Scene.create_private(name)
        try:
            self._apply_item_geometry(scene.add(source), geometry, self._runtime.video, ob)
        except Exception:  # noqa: BLE001 - release the scene if fitting fails, then re-raise
            scene.release()
            raise
        return scene

    def hydrate(
        self,
        document: dict,
        active_scenes: dict,
        content_source: Any | None = None,
        source_credentials: dict | None = None,
        *,
        before_activate: Callable[[], None] | None = None,
        media_only_source: Any | None = None,
    ) -> None:
        """Rebuild the scene graph from a document record and route the program.

        ``content_source`` (a libobs source fed by the content ingress) is placed
        for content layers according to their source mode; it is *referenced*, not
        owned, so the scene graph never releases it.

        ``source_credentials`` maps a source id to its ``{"username", "password"}``.
        It is passed alongside the document rather than inside it: the document
        record is persisted and cached, and a password must live in neither.

        ``before_activate`` runs after rebuilding, with the previous Program
        detached and before routing the new one. Exceptions abort activation;
        the caller owns synchronization with borrowers throughout the rebuild.
        """
        credentials = dict(source_credentials or {})
        self.clear()
        self._source_credentials = credentials
        if self._crop_render_callback is None:
            self._crop_render_callback = self._runtime.ob.add_main_render_callback(
                self.refresh_source_crops,
            )
        self._content_source = content_source
        self._media_only_source = content_source if media_only_source is None else media_only_source
        self._document_record = document
        ob = self._runtime.ob
        canvas = self._runtime.video
        sources_by_id = {
            src["id"]: src
            for src in (document.get("sources") or ())
            if isinstance(src, dict) and src.get("id")
        }
        scene_records = [
            record
            for record in (document.get("scenes") or ())
            if isinstance(record, dict) and record.get("id")
        ]
        # Pass 1: create every scene (empty) so a scene_reference layer can resolve
        # any target — including a forward reference — in pass 2.
        for scene_record in scene_records:
            scene_id = scene_record["id"]
            # Compositions belong to this graph, not libobs' public canvas.
            # Public canvas scenes retain an extra native reference in OBS 32.
            self._scenes[scene_id] = ob.Scene.create_private(f"solin-scene-{scene_id}")
        # Pass 2: populate each scene's layers.
        for scene_record in scene_records:
            scene_id = scene_record["id"]
            scene = self._scenes[scene_id]
            for layer in scene_record.get("layers") or ():
                if not layer.get("visible", True):
                    continue
                self._add_layer(ob, scene_id, scene, layer, canvas, sources_by_id, content_source)
        self._index_presentation_scenes()
        self._transitions.prepare_all()
        if before_activate is not None:
            before_activate()
        self._setup_program(active_scenes)

    def _add_layer(
        self,
        ob: Any,
        scene_id: str,
        scene: Any,
        layer: dict,
        canvas: Any,
        sources_by_id: dict,
        content_source: Any | None,
    ) -> None:
        source, owned = self._resolve_source(ob, layer, canvas, sources_by_id, content_source)
        source_available = source is not None
        is_content = self._is_content_layer(layer, sources_by_id)
        placeholder = None
        if source is None:
            source = self._create_color(ob, layer, canvas, _PLACEHOLDER_COLOR)
            owned = True
            if is_content:
                placeholder = source  # owned stand-in until content arrives
        if owned:
            self._sources.append(source)  # released on clear (runtime owns shared cams)
        item = scene.add(source)
        self._apply_item_geometry(item, layer, canvas, ob)
        record = {
            "scene_id": scene_id,
            "scene": scene,
            "item": item,
            "layer": layer,
            "placeholder": placeholder,
            "content_source": source if is_content and source_available else None,
            "content_mode": str(
                (sources_by_id.get(layer.get("source_id"), {}).get("configuration") or {}).get(
                    "mode", "presentation"
                )
            ),
            "is_content": is_content,
            "source_available": source_available,
            "referenced_scene_id": (
                str(
                    (sources_by_id[layer["source_id"]].get("configuration") or {}).get(
                        "target_scene_id",
                        "",
                    )
                )
                if (sources_by_id.get(layer.get("source_id")) or {}).get("type")
                == "scene_reference"
                else ""
            ),
        }
        self._scene_layers.setdefault(scene_id, []).append(record)
        layer_id = str(layer.get("id") or "")
        if layer_id:
            self._layer_items[(scene_id, layer_id)] = record
        if is_content:
            self._content_items.append(record)

    def _unavailable_camera_layers(self, device_id: str) -> dict[str, list[dict[str, Any]]]:
        definitions = {source["id"]: source for source in self._document_record.get("sources", ())}
        pending: dict[str, list[dict[str, Any]]] = {}
        device_key = local_camera_device_key(device_id)
        for records in chain(
            self._scene_layers.values(),
            *(presentation.layers.values() for presentation in self._retired_presentations),
        ):
            for record in records:
                source_id = record["layer"].get("source_id", "")
                definition = definitions.get(source_id, {})
                config = definition.get("configuration") or {}
                if (not record["source_available"] and definition.get("type") == "local_camera"
                        and local_camera_device_key(str(config.get("device_id", "")))
                        == device_key):
                    pending.setdefault(source_id, []).append(record)
        return pending

    def has_unavailable_camera(self, device_id: str) -> bool:
        """Whether a current or retained composition still needs this camera."""
        return bool(self._unavailable_camera_layers(device_id))

    def retry_unavailable_camera(self, device_id: str) -> bool:
        """Retry missing camera layers in current and retained compositions.

        Return whether a retry was attempted, including an unavailable result.
        The caller holds the window-output hydrate lock on the control thread.
        Existing capture sources retain their native reconnection ownership.
        """
        pending = self._unavailable_camera_layers(device_id)
        if not pending:
            return False
        definitions = {source["id"]: source for source in self._document_record.get("sources", ())}
        for records in pending.values():
            source, _owned = self._resolve_source(
                self._runtime.ob, records[0]["layer"], self._runtime.video,
                definitions, self._content_source,
            )
            if source is None:
                continue
            with self._crop_lock:
                for record in records:
                    old = record["item"]
                    item = record["scene"].add(source)
                    try:
                        self._apply_item_geometry(item, record["layer"], self._runtime.video, self._runtime.ob)
                        item.order_position = old.order_position
                    except Exception:  # noqa: BLE001 - leave the placeholder intact if installation fails
                        self._cropped_items.pop(id(item), None)
                        item.remove()
                        raise
                    old.remove()
                    self._cropped_items.pop(id(old), None)
                    record.update(item=item, source_available=True)
        return True

    def apply_layer_geometry(self, scene_id: str, layer_id: str, layer: dict) -> bool:
        """Update one layer's geometry on the live scene item (no rebuild).

        Returns ``False`` when the layer is not built in the current graph (e.g.
        a stale request after a re-hydrate), so the caller can reject it."""
        record = self._layer_items.get((scene_id, layer_id))
        if record is None:
            return False
        self._apply_item_geometry(
            record["item"],
            layer,
            self._runtime.video,
            self._runtime.ob,
        )
        record["layer"] = layer
        return True

    def _apply_item_geometry(
        self,
        item: Any,
        layer: dict,
        canvas: Any,
        ob: Any,
    ) -> None:
        rect = NormalizedRect.from_record(layer.get("rect") or NormalizedRect().to_record())
        crop = Crop.from_record(layer.get("crop") or {})
        fit_mode = _layer_fit_mode(layer).strip().lower()
        x = rect.x * canvas.width
        y = rect.y * canvas.height
        width, height = (
            max(1.0, rect.width * canvas.width),
            max(1.0, rect.height * canvas.height),
        )
        # Centre the anchor so rotation and negative scales preserve the
        # document's rect instead of rotating around libobs' default top-left.
        transform = ob.TransformInfo(
            pos=(x + width / 2, y + height / 2),
            bounds=(width, height),
            bounds_type=int(_bounds_type(ob, fit_mode)),
            bounds_alignment=_CENTER_ALIGNMENT,
            alignment=_CENTER_ALIGNMENT,
            scale=(-1.0 if layer.get("mirror_x", False) else 1.0,
                   -1.0 if layer.get("mirror_y", False) else 1.0),
            rotation=float(layer.get("rotation_degrees", 0.0)),
            crop_to_bounds=fit_mode == "cover",
        )
        item.defer_update_begin()
        try:
            item.set_transform(transform)
            with self._crop_lock:
                dimensions = self._set_item_crop(item, crop)
                if crop != Crop():
                    self._cropped_items[id(item)] = (item, crop, dimensions)
                else:
                    self._cropped_items.pop(id(item), None)
        finally:
            item.defer_update_end()

    @staticmethod
    def _set_item_crop(item: Any, crop: Crop) -> tuple[int, int]:
        if crop == Crop():
            item.crop = (0, 0, 0, 0)
            return (0, 0)
        source = item.source
        width, height = int(source.width), int(source.height)
        if width <= 0 or height <= 0:
            return (width, height)
        # Leave at least one source pixel visible even at very low resolutions.
        left = min(round(crop.left * width), max(0, width - 1))
        top = min(round(crop.top * height), max(0, height - 1))
        right = min(round(crop.right * width), max(0, width - left - 1))
        bottom = min(round(crop.bottom * height), max(0, height - top - 1))
        item.crop = (left, top, right, bottom)
        return (width, height)

    def refresh_source_crops(self, *_canvas_size: int) -> bool:
        """Resolve source-relative crop after source ticks and before composition."""
        # The video thread owns libobs' graphics mutex. Never wait for an editor
        # update which may be waiting for that mutex; retry on the next frame.
        if not self._crop_lock.acquire(blocking=False):
            return False
        try:
            for key, (item, crop, dimensions) in self._cropped_items.items():
                source = item.source
                current = (int(source.width), int(source.height))
                if current != dimensions:
                    self._cropped_items[key] = (item, crop, self._set_item_crop(item, crop))
            return True
        except Exception:  # noqa: BLE001 - native video callback boundary
            log.exception("Could not refresh scene source crop")
            return False
        finally:
            self._crop_lock.release()

    @staticmethod
    def _is_content_layer(layer: dict, sources_by_id: dict) -> bool:
        definition = sources_by_id.get(layer.get("source_id"))
        kind = definition.get("type") if definition else None
        return kind == "solin_content"

    def _resolve_source(
        self,
        ob: Any,
        layer: dict,
        canvas: Any,
        sources_by_id: dict,
        content_source: Any | None,
    ) -> tuple[Any | None, bool]:
        """Return ``(source, owned)`` for a layer, or ``(None, False)`` to fall
        back to a placeholder. ``owned`` sources are released on clear; shared
        camera sources and the content source are referenced, not owned."""
        definition = sources_by_id.get(layer.get("source_id"))
        kind = definition.get("type") if definition else None
        config = (definition.get("configuration") if definition else None) or {}

        if kind == "solin_content":
            return (
                self._media_only_source if config.get("mode") == "media_only" else content_source,
                False,
            )
        if kind == "color":
            return (self._create_color(ob, layer, canvas, _parse_color(str(config.get("color", "")))), True)
        if kind == "local_camera":
            device = str(config.get("device_id", ""))
            name = str(definition.get("name", "")) if definition else ""
            # Forward the complete persisted mode; Automatic is resolved once
            # by the runtime for every consumer of the shared capture.
            return (
                self._runtime.camera_source(
                    device, name,
                    pixel_format=str(config.get("pixel_format", "")),
                    native_format=str(config.get("native_format", "")),
                    width=int(config.get("width", 0) or 0),
                    height=int(config.get("height", 0) or 0),
                    fps_numerator=int(config.get("fps_numerator", 0) or 0),
                    fps_denominator=int(config.get("fps_denominator", 1)),
                    media_type=str(config.get("media_type", "") or ""),
                ),
                False,  # runtime-owned
            )
        if kind == "rtsp_camera":
            uri = str(config.get("uri", ""))
            if not uri:
                return (None, False)
            camera_id = str(layer.get("source_id", ""))
            uri = self._authenticated_uri(uri, camera_id)
            # Shared per camera, not per layer: an IP camera usually serves only one
            # or two concurrent streams, so a source per scene meant the first scene
            # connected and every other one was refused and rendered black.
            return (
                self._runtime.rtsp_source(
                    camera_id,
                    uri,
                    {
                        "is_local_file": False,
                        "input": uri,
                        "ffmpeg_options": _rtsp_ffmpeg_options(config),
                        "reconnect_delay_sec": 2,
                        # Discard probe packets and let incoming video pace capture.
                        # Sender timestamps can drift from the room's clock.
                        "buffering_mb": 0,
                        "live_video_only": True,
                        # ffmpeg_source otherwise starts only from `activate`, which
                        # fires for sources on an output channel. The editor preview,
                        # the projection route, and thumbnails only *show* the camera,
                        # so it would connect and never read a frame. Media sources
                        # opt out the same way (libobs_media_source).
                        "restart_on_activate": False,
                        # ffmpeg_source dumps its settings — the full URL included —
                        # at LOG_INFO on every update, and that stream reaches the
                        # log users attach to bug reports. An RTSP address routinely
                        # carries the camera password.
                        "log_changes": False,
                    },
                ),
                False,  # runtime-owned, like the shared local capture sources
            )
        if kind == "remote_participant":
            # A remote part-holder's camera in a hosted meeting: shared per slot,
            # since the slot is one RTP stream on a fixed port (participant_video).
            try:
                slot = int(config.get("slot", 1))
            except (TypeError, ValueError):
                return (None, False)
            return (self._runtime.participant_video_source(slot), False)
        if kind == "scene_reference":
            target = str(config.get("target_scene_id", ""))
            scene = self._scenes.get(target)
            # A nested scene: reference the target scene's source (owned by the
            # graph, so borrowed here — not released by the referencing item).
            return (scene.as_source(), False) if scene is not None else (None, False)
        if kind == "image":
            path = self._resolve_image_asset(str(config.get("asset_id", "")))
            if not path:
                return (None, False)  # unresolved → placeholder
            source = ob.Source.create(
                "image_source",
                f"solin-image-{layer.get('id', 'layer')}",
                {"file": path},
            )
            return (source, True)
        return (None, False)

    @staticmethod
    def _resolve_image_asset(asset_id: str) -> str | None:
        """Resolve a scene image asset id to an absolute file under the profile's
        images directory (passed to the sidecar via ``SOLIN_SCENE_IMAGES_DIR``).

        The id maps to a file named exactly ``asset_id`` or ``asset_id.*``; obs'
        image_source auto-detects the format from the file contents.
        """
        if not asset_id:
            return None
        import os
        from pathlib import Path

        root = os.environ.get("SOLIN_SCENE_IMAGES_DIR")
        if not root:
            return None
        base = Path(root)
        exact = base / asset_id
        if exact.is_file():
            return str(exact)
        try:
            matches = sorted(base.glob(f"{asset_id}.*"))
        except OSError:
            return None
        return str(matches[0]) if matches else None

    def _authenticated_uri(self, uri: str, source_id: str) -> str:
        """Put the stream login back into the URI, only for the connection.

        ffmpeg_source takes a single ``input`` string and the RTSP demuxer exposes
        no user/password option, so credentials can only reach the camera embedded
        in the URI. Solin keeps them out of the stored address and re-attaches them
        here, at the moment the source is created.

        Percent-encode on the way in: libavformat decodes the userinfo before
        authenticating, so a password containing @ : / ? # would otherwise arrive
        mangled or split the URI.
        """
        credentials = self._source_credentials.get(source_id) if source_id else None
        if not isinstance(credentials, dict):
            return uri
        username = str(credentials.get("username", ""))
        password = str(credentials.get("password", ""))
        if not username and not password:
            return uri
        try:
            parsed = urlsplit(uri)
        except ValueError:
            return uri
        if parsed.username is not None or parsed.password is not None:
            return uri  # the address already carries a login; do not double it
        host = parsed.hostname or ""
        if not host:
            return uri
        if ":" in host:
            host = f"[{host}]"  # IPv6 literals keep their brackets
        if parsed.port:
            host = f"{host}:{parsed.port}"
        userinfo = quote(username, safe="")
        if password:
            userinfo = f"{userinfo}:{quote(password, safe='')}"
        return urlunsplit(
            (parsed.scheme, f"{userinfo}@{host}", parsed.path, parsed.query,
             parsed.fragment)
        )

    @contextmanager
    def content_presentation(
        self,
        new_source: Any,
        *,
        media_only_source: Any | None = None,
    ) -> Iterator[PreparedContentPresentation]:
        """Prepare new scene instances without mutating any transition origin.

        Sources and cameras are shared; only composition instances change. Clone
        content scenes and their ancestors so nested scenes also preserve pixels.
        The accepted destination routes to a staged scene before publishing the
        new graph. Cancellation releases the candidates, leaving live routes intact.
        """
        media_only_source = new_source if media_only_source is None else media_only_source
        if new_source is self._content_source and media_only_source is self._media_only_source:
            yield PreparedContentPresentation(self._scenes, lambda: None, changes_graph=False)
            return
        affected = {record["scene_id"] for record in self._content_items}
        while True:
            ancestors = {
                scene_id for scene_id, records in self._scene_layers.items()
                if any(record["referenced_scene_id"] in affected for record in records)
            }
            expanded = affected | ancestors
            if expanded == affected:
                break
            affected = expanded
        candidates: dict[str, Any] = {}
        candidate_records: dict[str, list[dict[str, Any]]] = {}
        committed = False
        self._content_generation += 1
        try:
            for scene_id in self._scenes:
                if scene_id not in affected:
                    continue
                candidates[scene_id] = self._runtime.ob.Scene.create_private(
                    f"solin-content-{self._content_generation}-{scene_id}",
                )
            for scene_id, scene in candidates.items():
                records = candidate_records.setdefault(scene_id, [])
                for previous in self._scene_layers.get(scene_id, []):
                    target = previous["referenced_scene_id"]
                    source = (
                        (
                            media_only_source
                            if previous["content_mode"] == "media_only"
                            else new_source
                        )
                        if previous["is_content"]
                        else candidates[target].as_source()
                        if target in candidates
                        else previous["item"].source
                    )
                    item = scene.add(source)
                    record = dict(previous, scene=scene, item=item)
                    records.append(record)
                    if previous["is_content"]:
                        record.update(
                            content_source=source,
                            placeholder=None,
                            source_available=source is not None,
                        )
                    self._apply_item_geometry(
                        item,
                        previous["layer"],
                        self._runtime.video,
                        self._runtime.ob,
                    )

            def commit():
                nonlocal committed
                if committed:
                    return
                with self._crop_lock:
                    # The caller detaches editor readback and holds hydrate_lock.
                    # A preview must never retain an obsolete content generation.
                    self.clear_editor_source_preview()
                    retired = {scene_id: self._scenes[scene_id] for scene_id in candidates}
                    retired_sources = tuple(
                        record["content_source"]
                        for scene_id in candidates
                        for record in self._scene_layers.get(scene_id, [])
                        if record["content_source"] is not None
                    )
                    self._retired_presentations.append(_RetiredPresentation(
                        retired, retired_sources,
                        {scene_id: self._scene_layers[scene_id] for scene_id in candidates},
                    ))
                    for scene_id in candidates:
                        records = self._scene_layers.get(scene_id, [])
                        for record in records:
                            if record["is_content"]:
                                self._content_items.remove(record)
                        for record in candidate_records[scene_id]:
                            layer_id = str(record["layer"].get("id") or "")
                            if layer_id:
                                self._layer_items[(scene_id, layer_id)] = record
                            if record["is_content"]:
                                self._content_items.append(record)
                        self._scene_layers[scene_id] = candidate_records[scene_id]
                    self._scenes.update(candidates)
                    self._content_source = new_source
                    self._media_only_source = media_only_source
                    committed = True

            self._staged_scene_layers = candidate_records
            yield PreparedContentPresentation({**self._scenes, **candidates}, commit)
        finally:
            self._staged_scene_layers = {}
            if not committed:
                with self._crop_lock:
                    for records in candidate_records.values():
                        for record in records:
                            self._cropped_items.pop(id(record["item"]), None)
                for scene in candidates.values():
                    scene.release()

    def _create_color(self, ob: Any, layer: dict, canvas: Any, color: int) -> Any:
        rect = layer.get("rect") or {}
        width = max(1, round(float(rect.get("width", 1.0)) * canvas.width))
        height = max(1, round(float(rect.get("height", 1.0)) * canvas.height))
        return ob.Source.create(
            "color_source_v3",
            f"solin-color-{layer.get('id', 'layer')}",
            {"color": color, "width": width, "height": height},
        )

    def _setup_program(self, active_scenes: dict) -> None:
        program_scene_id = active_scenes.get(BusId.VIRTUAL_CAMERA.value)
        scene = self._scenes.get(program_scene_id) if program_scene_id else None
        if scene is None:
            return
        if self._program_channel is None:
            self._program_channel = self._runtime.acquire_channel()
        transition = self._transitions.prepared(FALLBACK_TRANSITION_KIND)
        self._transition = transition
        self._transition_kind = FALLBACK_TRANSITION_KIND
        self._active_scene_source = scene.as_source()
        transition.set_source(self._active_scene_source)
        self._active_scene_id = program_scene_id
        self._runtime.set_channel_source(self._program_channel, self._transition)

    def prepare(
        self,
        scene_id: str,
        model_kind: str,
        duration_ms: int,
        bus_id: str = BusId.VIRTUAL_CAMERA.value,
    ) -> dict | None:
        """Stage a switch to ``scene_id``. Returns a token + resolved transition,
        or None if the scene is unknown.

        The token remembers which output it was prepared for, so a take can only
        move the output it was staged against — a duplicated or reordered take
        can never swap the program using a token meant for the projection."""
        if scene_id not in self._scenes:
            return None
        fallback_applied = model_kind not in TRANSITION_SOURCE_IDS
        effective_kind = FALLBACK_TRANSITION_KIND if fallback_applied else model_kind
        if bus_id == BusId.VIRTUAL_CAMERA.value:
            self._transitions.prepared(effective_kind)
        self._token_seq += 1
        token = f"prep-{self._token_seq}"
        self._pending[token] = (scene_id, effective_kind, int(duration_ms), bus_id)
        return {
            "token": token,
            "kind": effective_kind,
            "fallback_applied": fallback_applied,
            "fallback_reason": "unsupported transition kind" if fallback_applied else "",
        }

    def pending_route(self, token: str) -> str | None:
        """Which output ``token`` was prepared for, or None if unknown."""
        pending = self._pending.get(token)
        return pending[3] if pending is not None else None

    def pending_scene(self, token: str) -> str | None:
        pending = self._pending.get(token)
        return pending[0] if pending is not None else None

    def take_projection(self, token: str, route: Any, *, scene_source: Any = None) -> bool:
        """Execute a prepared switch on the projection output's own transition."""
        pending = self._pending.pop(token, None)
        if pending is None or route is None:
            return False
        scene_id, model_kind, duration_ms, _bus = pending
        scene = self._scenes.get(scene_id)
        if scene is None:
            return False
        source = scene_source if scene_source is not None else scene.as_source()
        with self._morph_lock:
            if self._continues_morph(BusId.MEDIA_WINDOWS.value, model_kind, source):
                return True
            self._finish_morph(BusId.MEDIA_WINDOWS.value)
            if model_kind == MERGE_TRANSITION_KIND and self._begin_morph(
                BusId.MEDIA_WINDOWS.value, scene_id, route.scene_id, route.scene_source, source, duration_ms,
                show=lambda morph_source: route.show_morph(scene_id, morph_source, source),
                complete=route.complete_morph,
            ):
                return True
        return bool(route.start(scene_id, source, model_kind, duration_ms))

    def take(self, token: str, *, scene_source: Any = None) -> bool:
        """Execute a prepared switch, animating the program transition."""
        pending = self._pending.pop(token, None)
        if pending is None:
            return False
        scene_id, model_kind, duration_ms, _bus = pending
        scene = self._scenes.get(scene_id)
        if scene is None or self._transition is None:
            return False
        source = scene_source if scene_source is not None else scene.as_source()
        with self._morph_lock:
            if self._continues_morph(BusId.VIRTUAL_CAMERA.value, model_kind, source):
                return True
            self._finish_morph(BusId.VIRTUAL_CAMERA.value)
            if model_kind == MERGE_TRANSITION_KIND and self._begin_morph(
                BusId.VIRTUAL_CAMERA.value, scene_id, self._active_scene_id, self._active_scene_source,
                source, duration_ms,
                show=self._show_program_morph,
                complete=lambda: self._complete_program_morph(source),
            ):
                self._active_scene_id = scene_id
                self._active_scene_source = source
                return True
        if model_kind != self._transition_kind:
            self._swap_transition(model_kind)
        if not self._transition.start(source, duration_ms):
            if getattr(source, "_ptr", source) != getattr(
                self._active_scene_source, "_ptr", self._active_scene_source,
            ):
                return False
        self._active_scene_id = scene_id
        self._active_scene_source = source
        return True

    def discard(self, token: str) -> bool:
        """Consume a prepared switch without executing it on the program channel.

        The editor channel never drives an output: taking one of its scenes
        re-points the off-screen preview egress instead of animating a
        transition, so its prepared token is dropped here rather than through
        :meth:`take`. Returns ``False`` for an unknown token, matching
        :meth:`take`."""
        return self._pending.pop(token, None) is not None

    def _continues_morph(self, bus_id: str, model_kind: str, destination: Any) -> bool:
        """A repeated Take of the scene a merge is already heading to changes nothing."""
        morph = self._morphs.get(bus_id)
        return (
            morph is not None
            and model_kind == MERGE_TRANSITION_KIND
            and getattr(morph.destination_source, "_ptr", morph.destination_source)
            == getattr(destination, "_ptr", destination)
        )

    def _layers_for_morph(self, scene_id: str, *, staged: bool) -> list[dict[str, Any]]:
        committed = self._scene_layers.get(scene_id, ())
        records = self._staged_scene_layers.get(scene_id, committed) if staged else committed
        return [self._layer_with_morph_fit(record) for record in records]

    def _layer_with_morph_fit(self, record: dict[str, Any]) -> dict[str, Any]:
        # A color source is sized for its own layer, so only stretching keeps it
        # filling the rectangle on the way to another layer's shape.
        source_id = record["layer"].get("source_id")
        definition = next(
            (
                source for source in self._document_record.get("sources") or ()
                if isinstance(source, dict) and source.get("id") == source_id
            ),
            {},
        )
        if definition.get("type") != "color":
            return record
        return dict(record, layer=dict(record["layer"], fit_mode="stretch"))

    def _begin_morph(
        self,
        bus_id: str,
        scene_id: str,
        origin_scene_id: str | None,
        origin_source: Any,
        destination_source: Any,
        duration_ms: int,
        *,
        show: Callable[[Any], None],
        complete: Callable[[], None],
    ) -> bool:
        """Route a morph onto the output. False means the caller should dissolve.

        That covers scenes with nothing in common, and an origin whose layers are
        not known any more: the output may still be showing an older generation of
        the scene after another output's content Take rebuilt it.
        """
        if not origin_scene_id:
            return False
        known_origin = self.scene_source(origin_scene_id)
        if known_origin is None or origin_source is None or (
            getattr(known_origin, "_ptr", known_origin)
            != getattr(origin_source, "_ptr", origin_source)
        ):
            return False
        plan = plan_scene_morph(
            # The origin is on screen, so a staged content Take must not stand in for it.
            self._layers_for_morph(origin_scene_id, staged=False),
            self._layers_for_morph(scene_id, staged=True),
        )
        if not any(entry.role is MorphRole.MOVE for entry in plan):
            return False
        self._morph_seq += 1
        morph = LibobsSceneMorph(
            self._runtime,
            f"solin-morph-{self._morph_seq}",
            plan,
            destination_source,
            duration_ms,
            self._apply_morph_geometry,
            self._forget_morph_item,
            complete,
        )
        try:
            morph.build()
        except Exception:  # noqa: BLE001 - libobs boundary; a dissolve still reaches the scene
            log.warning("Could not build the merge transition", exc_info=True)
            return False
        try:
            show(morph.source)
        except Exception:  # noqa: BLE001 - libobs boundary; a dissolve still reaches the scene
            log.warning("Could not route the merge transition", exc_info=True)
            morph.release()
            return False
        try:
            morph.start()
        except Exception:  # noqa: BLE001 - libobs boundary; the destination must still show
            log.warning("Could not start the merge transition", exc_info=True)
            self._morphs[bus_id] = morph
            self._finish_morph(bus_id)
            return True
        self._morphs[bus_id] = morph
        if self._morph_thread is None:
            self._morph_thread = Thread(target=self._run_morphs, name="solin-scene-morph", daemon=True)
            self._morph_thread.start()
        return True

    def _apply_morph_geometry(self, item: Any, layer: dict) -> None:
        self._apply_item_geometry(item, layer, self._runtime.video, self._runtime.ob)

    def _forget_morph_item(self, item: Any) -> None:
        with self._crop_lock:
            self._cropped_items.pop(id(item), None)

    def _show_program_morph(self, morph_source: Any) -> None:
        if self._transition_kind != FALLBACK_TRANSITION_KIND:
            self._swap_transition(FALLBACK_TRANSITION_KIND)
        assert self._transition is not None  # take() checked before routing a morph
        self._transition.set_source(morph_source)

    def _complete_program_morph(self, destination: Any) -> None:
        if self._transition is not None:
            self._transition.set_source(destination)

    def _run_morphs(self) -> None:
        while True:
            with self._morph_lock:
                if not self._morphs:
                    self._morph_thread = None
                    return
                self._tick_morphs(time.monotonic())
            time.sleep(_MORPH_TICK_SECONDS)

    def _tick_morphs(self, now: float) -> None:
        for bus_id, morph in tuple(self._morphs.items()):
            try:
                finished = morph.tick(now)
            except Exception:  # noqa: BLE001 - libobs boundary; never strand an output mid-morph
                log.warning("Could not animate the merge transition", exc_info=True)
                finished = True
            if finished:
                self._finish_morph(bus_id)

    def _finish_morph(self, bus_id: str) -> None:
        morph = self._morphs.pop(bus_id, None)
        if morph is None:
            return
        try:
            morph.finish()
        except Exception:  # noqa: BLE001 - libobs boundary
            # The output is still showing it, so keep it until the next rebuild.
            self._stranded_morphs.append(morph)
            log.warning("Could not finish the merge transition", exc_info=True)

    def _swap_transition(self, model_kind: str) -> None:
        # Carry the live scene into the prepared transition before routing it.
        new_transition = self._transitions.prepared(model_kind)
        if self._active_scene_source is not None:
            new_transition.set_source(self._active_scene_source)
        old, self._transition = self._transition, new_transition
        self._transition_kind = model_kind
        if self._program_channel is not None:
            self._runtime.set_channel_source(self._program_channel, new_transition)
        if old is not None:
            try:
                old.clear()
            except Exception:  # noqa: BLE001 - libobs boundary
                log.debug("old transition clear errored", exc_info=True)

    def cancel_all(self) -> None:
        self._pending.clear()

    def clear(self) -> None:
        """Detach Program before releasing its graph; keep the reserved channel.

        A failed detachment propagates without releasing or mutating the graph.
        Its sources may still be rendered by the active output channel.
        """
        with self._morph_lock:
            for bus_id in tuple(self._morphs):
                self._finish_morph(bus_id)
        if self._program_channel is not None:
            self._runtime.set_channel_source(self._program_channel, None)
        self._transitions.reset_sources()
        with self._morph_lock:
            stranded, self._stranded_morphs = self._stranded_morphs, []
            for morph in stranded:
                morph.release()
        self.clear_editor_source_preview()
        self.set_media_preview_enabled(False)
        # Feeds rendering these are suspended before any rebuild; they rebuild
        # their stills on resume.
        for camera_source_id in tuple(self._camera_stills):
            self.release_camera_still(camera_source_id)
        with self._crop_lock:
            self._cropped_items.clear()
        self._pending.clear()
        self._content_items = []
        self._content_source = None
        self._media_only_source = None
        self._layer_items = {}
        self._scene_layers = {}
        self._presentation_scene_ids = frozenset()
        self._transition = None
        self._transition_kind = None
        self._active_scene_id = None
        self._active_scene_source = None
        for source in self._sources:
            try:
                source.release()
            except Exception:  # noqa: BLE001 - libobs boundary
                log.debug("placeholder source release errored", exc_info=True)
        for scene in self._scenes.values():
            try:
                scene.release()
            except Exception:  # noqa: BLE001 - libobs boundary
                log.debug("scene release errored", exc_info=True)
        for presentation in self._retired_presentations:
            for scene in presentation.scenes.values():
                try:
                    scene.release()
                except Exception:  # noqa: BLE001 - libobs boundary
                    log.debug("retired scene release errored", exc_info=True)
        self._retired_presentations.clear()
        self._sources.clear()
        self._scenes.clear()

    def shutdown(self) -> None:
        """Release everything, including the reserved output channel."""
        if self._crop_render_callback is not None:
            self._runtime.ob.remove_main_render_callback(self._crop_render_callback)
            self._crop_render_callback = None
        self.clear()
        self._transitions.shutdown()
        if self._program_channel is not None:
            try:
                self._runtime.release_channel(self._program_channel)
            except Exception:  # noqa: BLE001 - libobs boundary
                log.debug("release_channel errored", exc_info=True)
            self._program_channel = None
