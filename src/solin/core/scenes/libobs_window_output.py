"""Bind libobs ``Display``s to the app's native projection-window handles.

``set_window_targets`` hands the engine the application's native window handles;
each becomes an ``obs_display`` that renders its selected source or output
with letterboxing. libobs runs in the sidecar while the windows belong to the app
process — ``pylibobs`` ``Display.from_window`` binds to the server-global window
handle (X11 ``Window`` XID / Win32 ``HWND``); on X11 it opens its own connection
to ``$DISPLAY``.

Targets render an explicit editor scene, the player preview, the projection
transition, or the composited Program texture.

Thread-safety: draw callbacks run on libobs' graphics thread while ``hydrate``
rebuilds the scene graph on the handler thread. A per-scene callback resolves and
renders under :attr:`hydrate_lock`; the sidecar holds the same lock while it
clears/rebuilds the graph, so the callback never renders a released scene source.
"""

from __future__ import annotations

import logging
import threading
from typing import Any, Callable

from .ipc_protocol import require_non_negative_int
from .libobs_surface_output import LibobsSurfaceOutput, SurfaceBindingIdentity
from .libobs_window_target import (
    PreviewWindowBinding,
    WindowRenderRoute,
    WindowRenderSelection,
    WindowTargetError,
    WindowViewport,
    window_render_route,
    window_target_id,
)

log = logging.getLogger(__name__)

# Opaque black for the letterbox bars outside the rendered canvas.
_BACKGROUND_COLOR = 0xFF000000


# A display factory yields a Display-like object exposing add_draw_callback /
# resize / release. Injected so the manager is testable without pylibobs.
DisplayFactory = Callable[[int, int, int, int], Any]


def _default_display_factory(handle: int, width: int, height: int, background: int) -> Any:
    from pylibobs.display import Display

    return Display.from_window(handle, width, height, background_color=background)


class LibobsWindowOutput:
    """Manages one ``obs_display`` per native window handle."""

    def __init__(self, runtime: Any, display_factory: DisplayFactory | None = None) -> None:
        self._runtime = runtime
        self._display_factory = display_factory or _default_display_factory
        self._displays: dict[int, Any] = {}
        self._viewports: dict[int, WindowViewport] = {}
        # Replaced wholesale so the draw callback can read it without a lock.
        self._routes: dict[int, WindowRenderSelection] = {}
        self._preview_bindings: frozenset[PreviewWindowBinding] = frozenset()
        self._scene_resolver: Callable[[str], Any] | None = None
        self._projection_resolver: Callable[[], Any] | None = None
        self._media_preview_resolver: Callable[[int, int], Any] | None = None
        self._lock = threading.RLock()
        self._surfaces: LibobsSurfaceOutput | None = None

    @property
    def handles(self) -> tuple[int, ...]:
        return tuple(self._displays)

    @property
    def render_targets(self) -> tuple[WindowRenderSelection, ...]:
        """Live display routes, read without blocking the graphics thread."""
        native = tuple(self._routes.values())
        return native + (self._surfaces.render_targets if self._surfaces is not None else ())

    @property
    def preview_bindings(self) -> frozenset[PreviewWindowBinding]:
        bindings = self._preview_bindings
        surfaces = self._surfaces
        return bindings | surfaces.preview_bindings if surfaces is not None else bindings

    @property
    def hydrate_lock(self) -> "threading.RLock":
        """Held by per-scene draw callbacks; the sidecar holds it across a graph
        rebuild so a callback can't resolve a scene mid-clear."""
        return self._lock

    def set_projection_resolver(self, resolver: Callable[[], Any] | None) -> None:
        """Install the callable returning the projection transition's raw pointer."""
        self._projection_resolver = resolver

    def set_scene_resolver(self, resolver: Callable[[str], Any] | None) -> None:
        """Install the ``scene_id -> source`` resolver (the live scene graph's
        ``scene_source``). Re-resolved every frame, so a rebuilt graph is picked up."""
        with self._lock:
            self._scene_resolver = resolver

    def set_media_preview_resolver(self, resolver: Callable[[int, int], Any]) -> None:
        with self._lock:
            self._media_preview_resolver = resolver

    def set_targets(self, targets: list) -> None:
        """Reconcile the live displays against the requested window targets."""
        canvas = self._runtime.video
        wanted: dict[
            int, tuple[str | None, WindowViewport, tuple[int, int], WindowRenderSelection, int]
        ] = {}
        surface_targets: list[dict] = []
        failures: list[str | None] = []
        unbound: list[str | None] = []
        for target in targets:
            if not isinstance(target, dict) or not target.get("visible", True):
                continue
            if target.get("surface_endpoint"):
                surface_targets.append(target)
                continue
            target_id = window_target_id(target)
            try:
                handle = int(target.get("native_handle") or 0)
                if not handle:
                    continue
                selection = window_render_route(target)
                viewport = WindowViewport.from_target(target, (1, 1))
                binding_id = (
                    require_non_negative_int(target.get("surface_binding_id", 0), "preview binding id")
                    if selection[0] is WindowRenderRoute.PREVIEW else 0
                )
                size = viewport.pixel_size
            except (TypeError, ValueError, OverflowError):
                failures.append(target_id)
                unbound.append(target_id)
                continue
            wanted[handle] = target_id, viewport, size, selection, binding_id

        if surface_targets and self._surfaces is None:
            self._surfaces = LibobsSurfaceOutput(
                self._runtime, self._lock, self._resolve_source,
                preview_resolver=self._resolve_media_preview,
            )
        if self._surfaces is not None:
            try:
                self._surfaces.set_targets(surface_targets)
            except WindowTargetError as error:
                failures.extend(error.target_ids or (None,))
                unbound.extend(error.unbound_target_ids)

        with self._lock:
            for handle in list(self._displays):
                if handle not in wanted:
                    self._release_one(handle)

            preview_bindings: set[PreviewWindowBinding] = set()
            for handle, (target_id, viewport, size, selection, binding_id) in wanted.items():
                display = self._displays.get(handle)
                width, height = size
                if display is None:
                    if not self._create(handle, width, height, canvas):
                        failures.append(target_id)
                        unbound.append(target_id)
                        continue
                elif self._viewports[handle] != viewport and self._viewports[handle].pixel_size != size:
                    try:
                        display.resize(width, height)
                    except Exception:  # noqa: BLE001 - libobs boundary
                        failures.append(target_id)
                        log.warning("libobs display resize failed for handle %d", handle, exc_info=True)
                        viewport = self._viewports[handle]
                self._viewports[handle] = viewport
                if selection[0] is WindowRenderRoute.PREVIEW:
                    preview_bindings.add(viewport.preview_binding(binding_id))
            # One store, so a draw callback never sees a half-updated map.
            self._routes = {
                handle: route for handle, (_, _, _, route, _) in wanted.items() if handle in self._displays
            }
            self._preview_bindings = frozenset(preview_bindings)
        if failures:
            raise WindowTargetError(tuple(failures), unbound_target_ids=tuple(unbound))

    def _resolve_source(self, route: WindowRenderRoute, scene_id: str) -> Any:
        if route is WindowRenderRoute.SCENE:
            return self._scene_resolver(scene_id) if self._scene_resolver is not None else None
        return self._projection_resolver() if self._projection_resolver is not None else None

    def _resolve_media_preview(self, width: int, height: int) -> Any:
        resolver = self._media_preview_resolver
        return resolver(width, height) if resolver is not None else None

    def _create(self, handle: int, width: int, height: int, canvas: Any) -> bool:
        try:
            display = self._display_factory(handle, width, height, _BACKGROUND_COLOR)
        except Exception:  # noqa: BLE001 - a bad handle must not crash the engine
            log.warning("Could not create a libobs display for window handle %d", handle, exc_info=True)
            return False
        canvas_w, canvas_h = canvas.width, canvas.height

        def _draw(display_cx: int, display_cy: int) -> None:
            # This runs on libobs' graphics thread while it holds the graphics
            # mutex for the whole render pass. The reconcile/hydrate thread holds
            # ``self._lock`` while creating/destroying a display or rebuilding the
            # graph — operations that in turn need that same graphics mutex. So we
            # must NEVER block on ``self._lock`` here: doing so is a lock-order
            # inversion (self._lock ↔ graphics mutex) that deadlocks the whole
            # engine the instant an edit changes a window handle or re-hydrates.
            from pylibobs.display import (
                render_main_texture_letterboxed,
                render_source_letterboxed,
            )

            selection = self._routes.get(handle)
            if selection is None:
                return
            route, scene_id = selection
            if route is WindowRenderRoute.PROGRAM:
                # The main texture is owned by libobs and always valid: no lock.
                render_main_texture_letterboxed(canvas_w, canvas_h, display_cx, display_cy)
                return
            if route is WindowRenderRoute.PROJECTION:
                # The projection transition is created once and released only at
                # shutdown, so its pointer can be read without the lock too.
                render_source_letterboxed(
                    self._resolve_source(route, scene_id), canvas_w, canvas_h, display_cx, display_cy,
                )
                return
            # These routes render a borrowed scene source that a concurrent
            # rebuild may release. Skip this frame if graph publication is in flight.
            if self._lock.acquire(blocking=False):
                try:
                    selection = self._routes.get(handle)
                    if selection is None:
                        return
                    render_w, render_h = canvas_w, canvas_h
                    if selection[0] is WindowRenderRoute.PREVIEW:
                        render_w, render_h = display_cx, display_cy
                        source = self._resolve_media_preview(render_w, render_h)
                    elif selection[0] is WindowRenderRoute.SCENE:
                        source = self._resolve_source(*selection)
                    else:
                        return
                    render_source_letterboxed(
                        getattr(source, "_ptr", None), render_w, render_h, display_cx, display_cy,
                    )
                finally:
                    self._lock.release()

        try:
            display.add_draw_callback(_draw)
        except Exception:  # noqa: BLE001 - libobs boundary
            log.warning("Could not add a draw callback for window handle %d", handle, exc_info=True)
            try:
                display.release()
            except Exception:  # noqa: BLE001 - best-effort cleanup
                log.debug("display release after failed callback errored", exc_info=True)
            return False
        self._displays[handle] = display
        return True

    def _release_one(self, handle: int) -> None:
        display = self._displays.pop(handle, None)
        self._viewports.pop(handle, None)
        self._routes = {k: v for k, v in self._routes.items() if k != handle}
        if display is None:
            return
        try:
            display.release()
        except Exception:  # noqa: BLE001 - libobs boundary
            log.debug("display release errored for handle %d", handle, exc_info=True)

    def poll(self) -> tuple[SurfaceBindingIdentity, ...]:
        """Collect retired surfaces and return disconnected registrations."""
        return self._surfaces.poll() if self._surfaces is not None else ()

    def shutdown(self) -> None:
        if self._surfaces is not None:
            self._surfaces.shutdown()
            self._surfaces = None
        with self._lock:
            for handle in list(self._displays):
                self._release_one(handle)
            self._preview_bindings = frozenset()
