"""Deliver selected sources through the binding's native surface transport.

The binding owns graphics/IPC. This adapter owns only scene routing and demand,
using the same graph guard as native displays. The render callback never waits
for a scene rebuild or a slow receiving window.
"""
from __future__ import annotations

import logging
import threading
from typing import Any, Callable, NamedTuple

from .ipc_protocol import require_non_negative_int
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


def _preview_surface_size(viewport: WindowViewport, canvas: tuple[int, int]) -> tuple[int, int]:
    """Allocate at the window's aspect within the existing canvas pixel budget."""
    width, height = viewport.width, viewport.height
    limit_w, limit_h = canvas
    if (width >= height) != (limit_w >= limit_h):
        limit_w, limit_h = limit_h, limit_w
    if width == round(height * limit_w / limit_h) or height == round(width * limit_h / limit_w):
        # Qt rounds its inset canvas to whole logical pixels.
        return limit_w, limit_h
    # DPR is uniform, so it does not affect the aspect or the allocation limit.
    scale = min(limit_w / width, limit_h / height)
    return max(1, round(width * scale)), max(1, round(height * scale))


class SurfaceBindingIdentity(NamedTuple):
    target_id: str | None
    endpoint: str
    binding_id: int


class _SurfaceBinding(NamedTuple):
    producer: Any
    identity: SurfaceBindingIdentity
    size: tuple[int, int]
    selection: WindowRenderSelection
    viewport: WindowViewport


class LibobsSurfaceOutput:
    def __init__(self, runtime: Any, guard: threading.RLock,
                 source_resolver: Callable[[WindowRenderRoute, str], Any], *,
                 preview_resolver: Callable[[int, int], Any] | None = None) -> None:
        self._runtime = runtime
        self._guard = guard
        self._resolve = source_resolver
        self._resolve_preview = preview_resolver
        self._outputs: dict[str, _SurfaceBinding] = {}
        self._retired: list[Any] = []
        self._disconnections: list[SurfaceBindingIdentity] = []
        self._failed_bindings: set[SurfaceBindingIdentity] = set()
        self._closed = False
        self._callback: Any = None

    @property
    def render_targets(self) -> tuple[WindowRenderSelection, ...]:
        return tuple(binding.selection for binding in tuple(self._outputs.values()))

    @property
    def preview_bindings(self) -> frozenset[PreviewWindowBinding]:
        return frozenset(
            binding.viewport.preview_binding(binding.identity.binding_id)
            for binding in tuple(self._outputs.values())
            if binding.selection[0] is WindowRenderRoute.PREVIEW
        )

    def set_targets(self, targets: list[dict]) -> None:
        if self._closed:
            raise RuntimeError("Surface output is shut down")
        canvas = self._runtime.video.width, self._runtime.video.height
        wanted: dict[
            str, tuple[SurfaceBindingIdentity, WindowRenderSelection, tuple[int, int], WindowViewport]
        ] = {}
        failures: list[str | None] = []
        unbound: list[str | None] = []
        for target in targets:
            if not target.get("visible", True):
                continue
            target_id = window_target_id(target)
            try:
                selection = window_render_route(target)
                if selection[0] is WindowRenderRoute.PROGRAM:
                    raise ValueError("Surface output requires projection, player preview or an explicit scene")
                endpoint = str(target["surface_endpoint"])
                identity = SurfaceBindingIdentity(
                    target_id, endpoint,
                    require_non_negative_int(target.get("surface_binding_id", 0), "surface binding id"),
                )
                viewport = WindowViewport.from_target(target, canvas)
                size = (
                    _preview_surface_size(viewport, canvas)
                    if selection[0] is WindowRenderRoute.PREVIEW else canvas
                )
            except (TypeError, ValueError, OverflowError):
                failures.append(target_id)
                unbound.append(target_id)
                continue
            wanted[endpoint] = identity, selection, size, viewport

        with self._guard:
            self._close_retired()
            # An exhausted registration stays failed until it is withdrawn or replaced.
            self._failed_bindings.intersection_update(identity for identity, _, _, _ in wanted.values())
            for endpoint in self._outputs.keys() - wanted.keys():
                self._outputs.pop(endpoint).producer.close()

            for endpoint, (identity, selection, size, viewport) in wanted.items():
                target_id = identity.target_id
                if identity in self._failed_bindings:
                    failures.append(target_id)
                    unbound.append(target_id)
                    continue
                current = self._outputs.get(endpoint)
                producer_size = size
                if current is not None and current.size == size:
                    producer = current.producer
                else:
                    try:
                        # Both producers can share the receiver during handoff.
                        # Each producer owns its own Mach acknowledgement port.
                        producer = self._connect(endpoint, size)
                    except Exception as error:  # noqa: BLE001 - each receiving window is independent
                        failures.append(target_id)
                        if isinstance(error, ConnectionError):
                            log.debug("Surface receiver unavailable (%s)", target_id or endpoint)
                        else:
                            log.exception("Cannot connect surface output (%s)", target_id or endpoint)
                        if current is None:
                            unbound.append(target_id)
                            continue
                        # Keep rendering on the previous allocation until resize can be retried.
                        producer, producer_size = current.producer, current.size
                        viewport = current.viewport
                self._outputs[endpoint] = _SurfaceBinding(producer, identity, producer_size, selection, viewport)
                if current is not None and current.producer is not producer:
                    current.producer.close()

            if not self._outputs:
                self._remove_callback()

        if failures:
            raise WindowTargetError(tuple(failures), unbound_target_ids=tuple(unbound))

    def _connect(self, endpoint: str, size: tuple[int, int]) -> Any:
        from pylibobs.macos_surfaces import SurfaceProducer

        producer = SurfaceProducer(endpoint, *size)
        if self._callback is None:
            try:
                self._callback = self._runtime.ob.add_main_render_callback(self._render)
            except Exception:  # noqa: BLE001 - a candidate requires a working render callback
                producer.close()
                raise
        return producer

    def _remove_callback(self) -> None:
        callback, self._callback = self._callback, None
        if callback is not None:
            self._runtime.ob.remove_main_render_callback(callback)

    def _render(self, *_canvas: int) -> None:
        if not self._outputs:
            return
        # libobs invokes this callback once per video frame. A second wall-clock
        # limiter drops valid frames when native scheduling has slight jitter.
        if not self._guard.acquire(blocking=False):
            return
        try:
            canvas = self._runtime.video
            for endpoint, (producer, identity, size, selection, _) in tuple(self._outputs.items()):
                try:
                    if selection[0] is WindowRenderRoute.PREVIEW:
                        # Cocoa presents the fitted surface at its own aspect.
                        width, height = size
                        source = self._resolve_preview(width, height) if self._resolve_preview is not None else None
                    else:
                        width, height = canvas.width, canvas.height
                        source = self._resolve(*selection)
                    producer.render(source, canvas_width=width, canvas_height=height)
                except Exception as error:  # noqa: BLE001 - native render/transport boundary
                    del self._outputs[endpoint]
                    self._failed_bindings.add(identity)
                    self._retired.append(producer)
                    self._disconnections.append(identity)
                    if isinstance(error, ConnectionError):
                        log.debug("Surface receiver disconnected (%s)", identity.target_id or endpoint)
                    else:
                        log.warning("Surface output failed (%s)", identity.target_id or endpoint, exc_info=True)
        finally:
            self._guard.release()

    def _close_retired(self) -> None:
        while self._retired:
            self._retired[-1].close()
            self._retired.pop()

    def poll(self) -> tuple[SurfaceBindingIdentity, ...]:
        """Release retired producers and drain disconnected registrations.

        Reconciliation can release a retired producer before this call. Keep its
        notification pending until the control thread polls it. Native callback
        removal stays on that thread because libobs can wait for an active render.
        """
        if self._closed or not self._disconnections:
            return ()
        with self._guard:
            if not self._outputs:
                self._remove_callback()
            self._close_retired()
            disconnections = tuple(self._disconnections)
            self._disconnections.clear()
        return disconnections

    def shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._remove_callback()
        with self._guard:
            outputs, self._outputs = self._outputs, {}
            self._failed_bindings.clear()
            self._disconnections.clear()
            self._retired.extend(binding.producer for binding in outputs.values())
            self._close_retired()
