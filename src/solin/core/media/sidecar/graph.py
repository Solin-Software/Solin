"""Publish independent operator, editor, feed, projection and Program branches over shared OBS inputs."""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import ExitStack
from copy import copy
from functools import wraps
from threading import RLock
from time import monotonic
from typing import Any, Concatenate

from solin.core.cameras.diagnostics import CaptureError, CaptureIssue
from solin.core.scenes.room import PROGRAM_FEED, ROOM_PREFIX, ROOM_SCENE_PREFIX

from ..framing import ImageTransform
from ..image_adjustments import normalize_image
from ..protocol import FEED_PREFIX, THUMBNAIL_PREFIX
from . import scene_previews
from .cameras import Captures
from .composition import Composition, Layout, Selection, Sizes, scene_source
from .image_filters import ImageSources
from .room_grid import RoomGrid
from .runtime import CANVAS, CANVAS_FPS, Runtime
from .transform_animation import ProjectionTransformAnimation
from .transitions import Output
from .window_sources import WindowSources

# OBS discards unconsumed async frames on its next tick. Each sample spans 1/30 s
# of ticks, and their phase varies, so that a thumbnail alone cannot consistently
# miss a 15 or 10 fps input.
_THUMBNAIL_PERIOD_NS = 1_000_000_000 // 13
_THUMBNAIL_SPAN_NS = 1_000_000_000 // 30 - 1_000_000_000 // CANVAS_FPS
_THUMBNAIL_MIN_GAP_NS = 50_000_000


class View:
    """A fixed-size private scene. Only the graphics thread borrows its published source."""

    def __init__(self, runtime: Runtime, size: tuple[int, int], on_error: Callable[[str], None]):
        self._runtime = runtime
        self.size = size
        self.on_error = on_error
        self.feed = ""
        self.next_thumbnail_ns: int | None = None
        self.editor = False
        self.awaiting_scene = False
        self.motion = ProjectionTransformAnimation()
        self.source: Any = None
        self._item: Any = None
        self._lifetime = ExitStack()

    def attach(self, media: Any, still: tuple[int, int] | None) -> None:
        ob = self._runtime.ob
        with ExitStack() as stack:
            scene = ob.Scene.create_private("solin-media")
            stack.callback(scene.release)
            source = scene_source(self._runtime, scene, self.size)
            item = scene.add(media)
            stack.callback(item.release)
            lib = self._runtime.lib
            lib.obs_source_inc_showing(source._ptr)
            stack.callback(lib.obs_source_dec_showing, source._ptr)
            self._item = item
            if still:
                self.place(still)
            else:
                width, height = self.size
                item.set_transform(
                    ob.TransformInfo(
                        pos=(width / 2, height / 2),
                        bounds=self.size,
                        bounds_type=int(ob.BoundsType.SCALE_INNER),
                        alignment=int(ob.Alignment.CENTER),
                        bounds_alignment=int(ob.Alignment.CENTER),
                    )
                )
            with self._runtime.graphics():
                self._lifetime = stack.pop_all()
                self.source = source

    def place(self, still: tuple[int, int]) -> None:
        x, y, scale = self.motion.sample().placement(still, self.size)
        ob = self._runtime.ob
        self._item.set_transform(
            ob.TransformInfo(pos=(x, y), scale=(scale, scale), alignment=int(ob.Alignment.CENTER))
        )

    def close(self) -> None:
        if self.source is not None:
            with self._runtime.graphics():
                self.source = self._item = None
            self._lifetime.close()


def _serialized[**P, R](method: Callable[Concatenate[Graph, P], R]) -> Callable[Concatenate[Graph, P], R]:
    """Serialize control and preparation writes. Render callbacks only take OBS graphics."""

    @wraps(method)
    def run(self: Graph, /, *args: P.args, **kwargs: P.kwargs) -> R:
        with self._lock:
            return method(self, *args, **kwargs)

    return run


class Graph:
    """Keep target lifetimes independent of decoder replacement during a seek."""

    def __init__(self, runtime: Runtime) -> None:
        self._runtime = runtime
        self._media: Any = None
        self._presentation = 0
        self._views: list[View] = []
        self._lock = RLock()
        self._selection: Selection | None = None
        self._outputs: dict[View, Output] = {}
        self._previews: dict[str, View] = {}
        self._draft: dict = {}
        self._captures: Captures | None = None
        self._windows: WindowSources | None = None
        self._images = ImageSources(runtime)
        self._sizes: Sizes = {}
        self._failed: dict[str, str] = {}
        self._missing_windows: set[str] = set()
        self._scene_mode = False
        self.on_sizes_changed: Callable[[], None] = lambda: None
        self.on_retire: Callable[[], None] = lambda: None
        self._audience: dict[View, View] = {}
        self._main = View(runtime, CANVAS, logging.error)
        self._program_lifetime: ExitStack | None = None
        self._monitors: dict[View, tuple[View, View]] = {}
        self._warm = ExitStack()
        self._prepared_id = ""
        self._revoked_room = ""
        self._idle: Any = None
        self._show_idle = True
        self._static: object | None = object()
        self._still: tuple[int, int] | None = None
        self._initial: ImageTransform | None = None
        self._hidden = ProjectionTransformAnimation()

    @property
    @_serialized
    def rendering(self) -> bool:
        """Only a consumer of the current decoder can replace its hidden frame observer."""
        if self._media is None:
            return False
        with self._runtime.graphics():
            for view in self._views:
                if output := self._outputs.get(view):
                    if any(scene.content is self._media for scene in output.scenes()):
                        return True
                elif (
                    view is not self._main
                    and not view.editor
                    and not view.feed
                    and (
                        view not in self._audience
                        or (not self._show_idle and not self._scene_mode and not view.awaiting_scene)
                    )
                ):
                    return True
        return False

    @property
    @_serialized
    def idle_live(self) -> bool:
        if (
            self._show_idle
            and not self._scene_mode
            and any(not view.awaiting_scene for view in self._audience)
        ):
            return True
        with self._runtime.graphics():
            return any(
                scene.presentation == 0 and scene.has_content
                for output in self._outputs.values()
                for scene in output.scenes()
            )

    @_serialized
    def route(self, idle: bool) -> None:
        if idle != self._show_idle:
            with self._runtime.graphics():
                self._show_idle = idle
            self._refresh()

    def _set_channel(self, source: Any) -> None:
        ptr = self._runtime.ffi.NULL if source is None else source._ptr
        self._runtime.lib.obs_set_output_source(0, ptr)

    def _render_program(self, _width: int, _height: int) -> None:
        # The main mix renders channel zero itself, even without a single preview window.
        if self._selection and self._selection.grid and self._selection.grid.refresh():
            self._refresh_thumbnails()
        output = self._outputs.get(self._main)
        if output:
            self._advance_output(self._main, output)
        if self._selection and self._selection.prepare and (not output or not output.scene.has_camera):
            # Pending captures are showing but may be absent from every rendered scene.
            self._notify_sizes(False)

    def _refresh_thumbnails(self) -> None:
        for view, output in self._outputs.items():
            if view.next_thumbnail_ns is not None and output.scene.has_grid:
                view.next_thumbnail_ns = 0

    def _advance_output(self, view: View, output: Output) -> None:
        changed = output.scene.refresh()
        if changed or output.scene.has_camera:
            self._notify_sizes(changed)
        effect = output.effect
        if effect and not effect.active():
            self._finish_transition(view, output)
            if effect.origin.has_capture:
                self.on_retire()
            self.on_sizes_changed()

    def _finish_transition(self, view: View, output: Output) -> None:
        if view is self._main:
            # Detach the transition from OBS before releasing its native source.
            self._set_channel(output.scene.root.source)
            for _, transition in self._monitors.values():
                transition.close()
        output.finish()

    def program_frame(self, view: View) -> tuple[Any, object | None]:
        """Called under OBS graphics. The view token clears a previously published picture."""
        if monitor := self._monitors.get(view):
            if self._revoked_room and self._outputs[self._main].scene.layout.id.startswith(ROOM_SCENE_PREFIX):
                return None, view
            destination, transition = monitor
            return transition.source or destination.source, None
        if output := self._outputs.get(view):
            static = self._show_idle and self._static and not output.effect and not output.scene.has_capture
            # Skip placement refresh and GPU work together. Only a ready picture consumes a tick.
            deadline = view.next_thumbnail_ns
            if deadline is not None and not static and not self._revoked_room:
                now = self._runtime.lib.obs_get_video_frame_time()
                if now < deadline:
                    return None, None
                if now >= deadline + _THUMBNAIL_SPAN_NS:
                    # Advance on the video clock, never burst to catch up after a stall.
                    deadline = max(deadline + _THUMBNAIL_PERIOD_NS, now + _THUMBNAIL_MIN_GAP_NS)
            if not static or (view.feed and not output.scene.ready):
                self._advance_output(view, output)
            if self._revoked_room and output.scene.layout.id.startswith((ROOM_PREFIX, ROOM_SCENE_PREFIX)):
                return None, view
            if view.feed:
                if not output.scene.ready or output.scene.layout.raw_camera in self._failed:
                    return None, view
                if not output.scene.dynamic:
                    # An empty mapped scene is a valid picture, including during playback.
                    return None, output.scene.static_frame
            if static:
                return output.scene.root.source, output.scene.static_frame
            if (
                not self._show_idle
                and self._media is None
                and output.scene.has_content
                and not output.scene.has_capture
            ):
                # A replacement scene without any retained decoder picture must
                # clear the previous surface, particularly after room revocation.
                return (None, None) if output.scene.content is not None else (None, view)
            if deadline is not None:
                view.next_thumbnail_ns = deadline
            return output.source, None
        if view.feed or view.editor or (view in self._audience and (self._scene_mode or view.awaiting_scene)):
            return None, view
        if view in self._audience and self._show_idle:
            return self._audience[view].source, self._static
        return view.source, None

    @_serialized
    def replace_idle(self, source: Any, *, static: bool) -> None:
        """Build candidate placements first. Publish all displays in a single render boundary."""
        if self._selection:
            # A rejected scene allocation must leave the old producer borrowed and visible.
            if self._show_idle:
                self._publish(self._selection, self._draft, idle=source)
            with self._runtime.graphics():
                self._idle, self._static = source, object() if static else None
                if self._show_idle:
                    self._notify_sizes()
            return
        candidate: dict[View, View] = {}
        try:
            for view in self._audience:
                layer = View(self._runtime, view.size, view.on_error)
                candidate[view] = layer
                if source is not None:
                    layer.attach(source, None)
        except BaseException:
            for layer in candidate.values():
                layer.close()
            raise
        with self._runtime.graphics():
            previous, self._audience = self._audience, candidate
            self._idle, self._static = source, object() if static else None
        for layer in previous.values():
            layer.close()

    @_serialized
    def add(
        self,
        width: int,
        height: int,
        on_error: Callable[[str], None],
        *,
        audience: bool = False,
        editor: bool = False,
        awaiting_scene: bool = False,
        feed: str = "",
    ) -> View:
        view = View(self._runtime, (width, height), on_error)
        view.feed = feed
        view.editor = editor
        view.awaiting_scene = awaiting_scene
        if self._media is not None:
            self._attach(view)
        before = self.routes() if audience and self._selection else None
        if audience:
            layer = View(self._runtime, view.size, on_error)
            try:
                if self._idle is not None and not self._scene_mode and not awaiting_scene:
                    layer.attach(self._idle, None)
                self._audience[view] = layer
            except BaseException:
                view.close()
                raise
        self._views.append(view)
        try:
            if self._selection and (editor or audience or feed):
                self._publish(self._selection, self._draft, idle=self._idle, before=before)
        except BaseException:
            self.remove(view)
            raise
        return view

    @_serialized
    def remove(self, view: View) -> None:
        with self._runtime.graphics():
            before = self._routes()
            output = self._outputs.pop(view, None)
            monitors = self._monitors.pop(view, ())
            layer = self._audience.pop(view, None)
            if before != self._routes():
                self.on_sizes_changed()
        for monitor in monitors:
            monitor.close()
        if output:
            if any(scene.has_capture for scene in output.scenes()):
                self.on_retire()
            output.close()
        if layer:
            layer.close()
        self._views.remove(view)
        if not self._views:
            self._hidden = view.motion
        view.close()

    @_serialized
    def attach(self, media: Any, *, framing: ImageTransform | None = None, presentation: int = 1) -> None:
        self._media = media
        self._presentation = presentation
        self._initial = framing
        if framing is not None:
            self._still = media.width, media.height
            self._hidden.set_target(self._prepared(CANVAS), animate=False)
        for view in self._views:
            try:
                self._attach(view)
            except Exception:  # noqa: BLE001 - a scene allocation failure must not retire the decoder
                logging.exception("Cannot attach media to surface")
                view.on_error("surface_unavailable")

        if not self._show_idle:
            self._refresh()

    def _prepared(self, size: tuple[int, int]) -> ImageTransform:
        assert self._initial and self._still
        return self._initial.adjusted(self._still, size[0] / size[1], constrain=True)

    def _attach(self, view: View) -> None:
        if (view is self._main or view.feed) and not self._still:
            return
        if self._initial is not None:
            view.motion.set_target(self._prepared(view.size), animate=False)
        elif self._still:
            # Join an applied transform mid-motion without restarting its clock.
            view.motion = copy(self._views[0].motion if self._views else self._hidden)
        view.attach(self._media, self._still)

    @property
    @_serialized
    def animating(self) -> bool:
        return any(v.motion.is_active for v in self._views) if self._views else self._hidden.is_active

    @_serialized
    def frame_still(self, target: ImageTransform, *, animate: bool) -> None:
        self._initial = None
        if not self._views:
            self._hidden.set_target(target, animate=animate)
        for view in self._views:
            view.motion.set_target(target, animate=animate)
        self.advance()

    @_serialized
    def advance(self) -> None:
        assert self._still
        if not self._views:
            self._hidden.sample()
            return
        with self._runtime.graphics():
            for view in self._views:
                if view.source is not None:
                    try:
                        view.place(self._still)
                    except Exception:  # noqa: BLE001 - retire only the affected surface
                        logging.exception("Cannot place still on surface")
                        view.on_error("surface_unavailable")

    @_serialized
    def close(self) -> None:
        self._media = self._still = self._initial = None
        self._hidden.reset()
        for view in self._views:
            view.close()
            view.motion.reset()
        # The previous composition holds its own OBS references. Keep it until
        # the next presentation, seek replacement or idle route is ready.

    def _content(self, view: View, selection: Selection, idle: Any) -> Any:
        if self._show_idle:
            return idle
        if self._still and not (view.editor and selection.message["layerId"]):
            return view.source
        return self._media

    def _failures(self, selection: Selection) -> dict[str, str]:
        if self._captures is None:
            return selection.failed
        failures = selection.failed.copy()
        for camera in selection.cameras:
            if camera["id"] in selection.camera_sources and (issue := self._captures.issue(camera)):
                failures[camera["id"]] = CaptureIssue.sanitize(issue)
        return failures

    def _revoke_room(self, room_id: str) -> None:
        """Under OBS graphics, stop publication before the worker can retire the inputs."""
        self._revoked_room = room_id
        for view, output in self._outputs.items():
            if output.effect and any(
                scene.layout.id.startswith(ROOM_SCENE_PREFIX) for scene in output.scenes()
            ):
                self._finish_transition(view, output)
        main = self._outputs.get(self._main)
        if main and main.scene.layout.id.startswith(ROOM_SCENE_PREFIX):
            self._set_channel(None)

    def _update_status(self, resized: bool) -> bool:
        """Observe readiness on the render clock. Captures owns the visible-frame timeout."""
        selection = self._selection
        if not selection:
            return False
        failed = self._failures(selection)
        missing = (
            selection.missing_windows() if resized or selection.preparing_windows else self._missing_windows
        )
        prepared = ""
        if (
            selection.prepare
            and selection.preparing_windows.isdisjoint(missing)
            and selection.preparing_cameras.isdisjoint(failed)
            and all(
                selection.camera_sources[key].width and selection.camera_sources[key].height
                for key in selection.preparing_cameras
            )
        ):
            prepared = selection.prepare.id
        sizes = selection.sizes(self._idle if self._show_idle else self._media) if resized else self._sizes
        if (
            sizes == self._sizes
            and failed == self._failed
            and missing == self._missing_windows
            and prepared == self._prepared_id
        ):
            return False
        self._missing_windows = missing
        self._sizes, self._failed, self._prepared_id = sizes, failed, prepared
        return True

    def _notify_sizes(self, resized: bool = True) -> None:
        if self._update_status(resized):
            self.on_sizes_changed()

    def sizes(self) -> Sizes:
        return self.status()["sizes"]

    def _routes(self) -> dict:
        main = self._outputs.get(self._main)
        # With no windows, retain the requested route for the next attachment.
        # During a gated take, a late window may still be blank beside an older one.
        live = next(
            (output.scene.layout.id for view, output in self._outputs.items() if view in self._audience), ""
        )
        if not self._audience and self._selection and self._selection.live:
            live = self._selection.live.id
        outgoing = {o.effect.origin.layout.id for o in self._outputs.values() if o.effect}
        projection: set[str] = set()
        program: set[str] = set()
        for view, output in self._outputs.items():
            if view is self._main or view in self._audience:
                for scene in output.scenes():
                    destination = program if view is self._main else projection
                    destination.update(scene.camera_ids)
                    if scene.has_grid and self._selection and self._selection.grid:
                        destination.update(self._selection.grid.slots)
        return dict(
            liveId=live,
            programId=main.scene.layout.id if main else "",
            virtualCamera=bool(
                main
                and self._selection
                and self._selection.message.get("virtualCamera", not self._selection.room)
            ),
            roomId=self._selection.room.id if self._selection and self._selection.room else "",
            roomReady=bool(self._selection and self._selection.grid and not self._revoked_room),
            preparedId=self._prepared_id,
            outgoingIds=sorted(outgoing),
            projectionCameras=sorted(projection),
            programCameras=sorted(program),
        )

    def routes(self) -> dict:
        with self._runtime.graphics():
            return self._routes()

    def status(self) -> dict:
        with self._runtime.graphics():
            self._update_status(True)
            feeds = self._selection.feed_cameras if self._selection and self._failed else {}
            return dict(
                sizes=self._sizes,
                errors=self._failed,
                missingWindowLayerIds=sorted(self._missing_windows),
                imageAdjustmentsAvailable=self._runtime.image_adjustments_available,
                failedSceneIds=[
                    key
                    for key, cameras in feeds.items()
                    if not key.startswith("@camera:") and not cameras.isdisjoint(self._failed)
                ],
                **self._routes(),
            )

    def configure(self, message: dict) -> dict:
        current = self._selection
        previous = current.room if current else None
        room_id = message.get("roomId", "")
        replacing = previous is not None and previous.id != room_id
        releasing = previous is not None and not room_id
        try:
            selection = Selection(message)
            if selection.room_take and (not previous or replacing):
                raise ValueError("Room take requires private preparation")
            if current and previous and not replacing:
                if (
                    not selection.room
                    or not selection.room.can_follow(previous)
                    or message["profileId"] != current.message["profileId"]
                ):
                    raise ValueError("Room session bindings cannot change")
                releasing = current.room_take and not selection.room_take
            if previous and replacing:
                releasing = True
                with self._runtime.graphics():
                    self._revoke_room(previous.id)
                if room_id:
                    # A coalesced replacement must release listeners before reusing their ports.
                    self._configure(Selection(message | dict(roomId="", roomSlots=())), {})
            return self._configure(selection, {})
        except Exception:
            # Keep an authorized composition on failed scene changes. A failed
            # return or revocation must never restore the retiring group.
            if releasing:
                self.shutdown()
            elif current and not replacing and current is self._selection:
                current.restrict_video(message)
                if current.room and current.grid:
                    with self._runtime.graphics():
                        current.grid.reflow(current.room)
            raise

    def _configure(self, selection: Selection, draft: dict) -> dict:
        with self._runtime.graphics():
            self._scene_mode = True
        previous_grid = self._selection.grid if self._selection else None
        try:
            if selection.windows:
                if self._windows is None:
                    self._windows = WindowSources(self._runtime)
                selection.window_sources = self._windows.acquire(
                    selection.message["profileId"], selection.windows
                )
            if selection.cameras or selection.room:
                if self._captures is None:
                    self._captures = Captures(self._runtime)
                if selection.room:
                    selection.grid = previous_grid or RoomGrid(self._runtime, selection.room, self._captures)
                    selection.grid.configure(selection.participants)
                for camera in selection.cameras:
                    try:
                        raw = self._captures.get(camera)
                    except CaptureError as error:
                        selection.failed[camera["id"]] = CaptureIssue.sanitize(error.issue)
                    except RuntimeError:
                        selection.failed[camera["id"]] = CaptureIssue.UNAVAILABLE
                    else:
                        selection.camera_sources[camera["id"]] = raw
                        if camera.get("image"):
                            selection.adjusted[camera["id"]] = self._images.adjusted(raw, camera["image"])
            with self._lock, ExitStack() as warm:
                warming = {
                    id(selection.window_sources[key]): selection.window_sources[key]
                    for key in selection.preparing_windows
                    if key in selection.window_sources
                }
                for key in selection.preparing_cameras:
                    source = selection.camera_sources.get(key)
                    if source is None:
                        selection.failed.setdefault(key, CaptureIssue.UNAVAILABLE)
                        continue
                    warming[id(source)] = source
                for source in warming.values():
                    lib = self._runtime.lib
                    lib.obs_source_inc_showing(source._ptr)
                    warm.callback(lib.obs_source_dec_showing, source._ptr)
                if (warming or selection.grid) and not selection.program:
                    ob = self._runtime.ob
                    handle = ob.add_main_render_callback(self._render_program)
                    warm.callback(ob.remove_main_render_callback, handle)
                self._publish(selection, draft, idle=self._idle)
                previous, self._warm = self._warm, warm.pop_all()
                previous.close()
                # Retire any media-only idle placements created before scene mode began.
                for layer in self._audience.values():
                    layer.close()
                return self.status()
        finally:
            if self._selection is selection:
                if previous_grid and previous_grid is not selection.grid:
                    previous_grid.close()
            elif selection.grid and selection.grid is not previous_grid:
                selection.grid.close()
            self.retire_captures()

    def retire_captures(self) -> None:
        if self._captures is None and self._windows is None:
            return
        with self._runtime.graphics():
            borrowed: set[int] = set()
            if self._selection:
                borrowed.update(id(source) for source in self._selection.camera_sources.values())
                borrowed.update(id(source) for source in self._selection.window_sources.values())
                borrowed.update(map(id, self._selection.adjusted.values()))
                if self._selection.grid:
                    borrowed.update(self._selection.grid.borrowed())
            for output in self._outputs.values():
                for scene in output.scenes():
                    borrowed.update(scene.borrowed)
        self._images.retain(borrowed)
        if self._captures:
            self._captures.retain(borrowed)
        if self._windows:
            self._windows.retain(borrowed)

    @_serialized
    def image_draft(self, drafts: dict) -> None:
        if not self._selection:
            return
        current = self._selection.image_drafts
        current.update({key: normalize_image(drafts[key]) for key in current.keys() & drafts.keys()})
        self._update_images(self._selection, self._outputs)

    @staticmethod
    def _update_images(selection: Selection, outputs: dict[View, Output]) -> None:
        drafts = selection.image_drafts
        if not drafts:
            return
        for view, output in outputs.items():
            if output.scene.image_preview and view.feed in drafts:
                output.scene.image_preview.update(drafts[view.feed])

    def reconcile(self) -> dict:
        if self._captures:
            self._captures.reconcile()
        if self._selection and (self._captures or self._selection.windows):
            return self._configure(Selection(self._selection.message), self._draft)
        return self.status()

    @_serialized
    def draft(self, layer: dict) -> None:
        if not self._selection or self._selection.message["layerId"]:
            return
        with self._runtime.graphics():
            for view, output in self._outputs.items():
                if view.editor:
                    output.scene.draft(layer)
            self._draft = layer

    def _refresh(self) -> None:
        if self._selection:
            try:
                self._publish(self._selection, self._draft, idle=self._idle)
                with self._runtime.graphics():
                    self._notify_sizes()
            except Exception:  # noqa: BLE001 - do not propagate an allocation failure into the player
                logging.exception("Cannot refresh scene inputs")
                for view in self._outputs:
                    view.on_error("surface_unavailable")

    def _target(self, view: View, selection: Selection) -> tuple[Layout | None, bool | None]:
        if view is self._main:
            return selection.program, selection.message.get("programVisual")
        if view in self._audience:
            return selection.live, selection.message.get("visualRoute")
        if view.editor:
            return selection.editor, None
        if view.feed:
            return selection.feeds.get(view.feed), None
        return None, None

    def preview_subscription(self) -> dict:
        """Expose only the remote views admitted by the committed selection."""
        with self._runtime.graphics():
            token = self._selection.message.get("previewToken", "") if self._selection else ""
            return dict(
                previewToken=token,
                feeds={target: target.removeprefix(scene_previews.PREFIX) for target in self._previews},
            )

    def preview(self, token: str, key: str) -> tuple[bytes, int] | None:
        """Borrow only the committed composition belonging to this subscription."""
        with self._runtime.graphics():
            if not token or not self._selection or self._selection.message.get("previewToken") != token:
                return None
            view = self._previews.get(scene_previews.PREFIX + key)
            if not view or not (output := self._outputs.get(view)) or output.scene.layout.id != key:
                return None
            self._advance_output(view, output)
            if not output.scene.ready:
                return None
            return self._runtime.ob.render_source_to_bgra(output.source, *view.size)

    def _preview_views(self, selection: Selection, rollback: ExitStack) -> dict[str, View]:
        views = {}
        for target in selection.feeds:
            if not target.startswith(scene_previews.PREFIX):
                continue
            view = self._previews.get(target)
            if view is None:
                view = View(self._runtime, scene_previews.SIZE, logging.error)
                view.feed = target
                self._views.append(view)
                rollback.callback(self.remove, view)
                if self._media is not None:
                    self._attach(view)
            views[target] = view
        return views

    def _program_monitors(
        self, selection: Selection, main: Output | None, rollback: ExitStack
    ) -> dict[View, tuple[View, View]]:
        """Scale the actual channel source, including native and merge transitions."""
        monitors = {}
        if main is None:
            return monitors
        feeds = selection.message.get("feeds", {})
        for view in self._views:
            if not view.feed.startswith(FEED_PREFIX) or feeds.get(view.feed) != PROGRAM_FEED:
                continue
            if main is self._outputs.get(self._main) and view in self._monitors:
                monitors[view] = self._monitors[view]
                continue
            destination = View(self._runtime, view.size, view.on_error)
            transition = View(self._runtime, view.size, view.on_error)
            rollback.callback(destination.close)
            rollback.callback(transition.close)
            destination.attach(main.scene.root.source, None)
            # A late attachment can race an existing transition's last render tick.
            with self._runtime.graphics():
                if main.effect:
                    transition.attach(main.effect.source, None)
            monitors[view] = destination, transition
        return monitors

    def _publish(self, selection: Selection, draft: dict, *, idle: Any, before: dict | None = None) -> None:
        """Prepare all branches before committing together. Transfer origins only on success."""
        prepared: dict[View, Output] = {}
        previous = self._outputs
        with ExitStack() as rollback, ExitStack() as program:
            previews = self._preview_views(selection, rollback)
            if selection.program and self._main not in self._views:
                if self._media is not None:
                    self._attach(self._main)
                self._views.append(self._main)
                program.callback(self.remove, self._main)
                ob = self._runtime.ob
                handle = ob.add_main_render_callback(self._render_program)
                program.callback(ob.remove_main_render_callback, handle)
            # Entry, room changes and return share one preparation gate. Ordinary
            # application takes leave the independent projection route free.
            room_pending = selection.prepare and (
                selection.room_take or selection.prepare.id.startswith(ROOM_SCENE_PREFIX)
            )
            for view in self._views:
                layout, expected_visual = self._target(view, selection)
                if not layout:
                    continue
                old = previous.get(view)
                # A visual edge and an automatic scene change form one take. Keep
                # the previous Program picture through preparation and PTZ motion.
                holding = (
                    selection.prepare
                    and old
                    and old.scene.layout.id == layout.id
                    and (view is self._main or (view in self._audience and room_pending))
                )
                # A normal return retains the room until both outputs finish. Revocation
                # must bypass decoder waits and never start another transition.
                revoked = bool(
                    old and old.scene.layout.id.startswith(ROOM_SCENE_PREFIX) and not selection.room
                )
                if not revoked and (
                    holding or (expected_visual is not None and expected_visual != (not self._show_idle))
                ):
                    if old:
                        prepared[view] = old
                    continue
                content = self._content(view, selection, idle)
                if old and not self._show_idle and self._media is None and old.scene.layout.id == layout.id:
                    # During decoder replacement the old scene still owns the last native picture.
                    # Rebinding a different target must not replace it with an empty composition.
                    content = old.scene.content
                if old and old.scene.matches(layout, selection, content):
                    prepared[view] = old
                    continue
                presentation = 0 if self._show_idle else self._presentation
                scene = Composition(self._runtime, view.size, layout, selection, content, presentation)
                spec = None if view.editor or view.feed or revoked else selection.transitions[layout.id]
                prepared[view] = Output.prepare(self._runtime, old, scene, spec, rollback)

            self._update_images(selection, prepared)
            main = prepared.get(self._main)
            monitors = self._program_monitors(selection, main, rollback)
            with self._runtime.graphics():
                if selection.room and selection.room.id == self._revoked_room:
                    raise ValueError("Room session revoked")
                if selection.grid and selection.room:
                    selection.grid.reflow(selection.room)
                    if selection.grid.refresh():
                        self._refresh_thumbnails()
                now = monotonic()
                for view, output in prepared.items():
                    if view.editor and not selection.message["layerId"]:
                        output.scene.draft(draft)
                    if output is not previous.get(view):
                        output.start(now)
                        if view.feed.startswith(THUMBNAIL_PREFIX):
                            # A new composition must be visible on its first render callback.
                            view.next_thumbnail_ns = 0
                refresh = self._selection is selection
                if refresh and before is None:
                    before = self._routes()
                if not main or not main.effect:
                    for _, transition in monitors.values():
                        transition.close()
                old_monitors, self._monitors = self._monitors, monitors
                if main is not previous.get(self._main):
                    self._set_channel(main.source if main else None)
                retired = self._previews.keys() - previews.keys()
                previous_previews, self._previews = self._previews, previews
                self._outputs = prepared
                self._selection = selection
                self._revoked_room = ""
                self._draft = draft
                if refresh and before != self._routes():
                    self.on_sizes_changed()
            rollback.pop_all()
            for view, pair in old_monitors.items():
                if pair is not monitors.get(view):
                    for monitor in pair:
                        monitor.close()
            for target in retired:
                self.remove(previous_previews[target])
            if selection.program and not self._program_lifetime:
                self._program_lifetime = program.pop_all()
            elif not selection.program and self._program_lifetime:
                self._program_lifetime.close()
                self._program_lifetime = None

        for view, old in previous.items():
            new = prepared.get(view)
            if old is not new:
                if refresh and any(scene.has_capture for scene in old.scenes()):
                    self.on_retire()
                old.finish()
                if not new or not new.effect:
                    old.scene.close()

    @_serialized
    def shutdown(self) -> None:
        if not self._selection and not self._captures and not self._windows:
            return
        with self._runtime.graphics():
            if self._main in self._outputs:
                self._set_channel(None)
            self._failed = {}
            self._missing_windows = set()
            self._prepared_id = ""
            grid = self._selection.grid if self._selection else None
            self._revoked_room = ""
            outputs, self._outputs = self._outputs, {}
            monitors, self._monitors = self._monitors, {}
            self._selection = None
            self._sizes = {}
        for pair in monitors.values():
            for monitor in pair:
                monitor.close()
        if self._program_lifetime:
            self._program_lifetime.close()
            self._program_lifetime = None
        for view in self._previews.values():
            self.remove(view)
        self._previews.clear()
        self._warm.close()
        for output in outputs.values():
            output.close()
        if grid:
            grid.close()
        if self._windows:
            self._windows.retain(set())
            self._windows = None
        self._images.retain(set())
        if self._captures:
            self._captures.close()
            self._captures = None
