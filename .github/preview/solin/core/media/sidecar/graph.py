"""Single-input preview in destination coordinates, independent of the program canvas."""

from contextlib import ExitStack
from typing import Any

from .runtime import Runtime


class Graph:
    """Publish and retire under OBS graphics. Release owners outside the render lock."""

    def __init__(self, runtime: Runtime) -> None:
        self._runtime = runtime
        self._source: Any = None
        self._item: Any = None
        self._viewport = (0, 0)
        self._lifetime = ExitStack()

    def attach(self, media: Any) -> None:
        with ExitStack() as stack:
            scene = self._runtime.ob.Scene.create_private("solin-preview")
            stack.callback(scene.release)
            item = scene.add(media)
            stack.callback(item.release)
            source = scene.as_source()
            lib = self._runtime.lib
            lib.obs_source_inc_showing(source._ptr)
            stack.callback(lib.obs_source_dec_showing, source._ptr)
            with self._runtime.graphics():
                self._source = source
                self._item = item
                self._viewport = (0, 0)
                self._lifetime = stack.pop_all()

    def resolve(self, width: int, height: int) -> Any:
        """Borrow until the caller leaves the current OBS graphics context."""
        if self._source is None or width <= 0 or height <= 0:
            return None
        if self._viewport != (width, height):
            ob = self._runtime.ob
            self._item.set_transform(
                ob.TransformInfo(
                    pos=(width / 2, height / 2),
                    bounds=(width, height),
                    bounds_type=int(ob.BoundsType.SCALE_INNER),
                    alignment=int(ob.Alignment.CENTER),
                    bounds_alignment=int(ob.Alignment.CENTER),
                )
            )
            self._viewport = width, height
        return self._source

    def close(self) -> None:
        if self._source is not None:
            with self._runtime.graphics():
                self._source = self._item = None
            self._lifetime.close()
