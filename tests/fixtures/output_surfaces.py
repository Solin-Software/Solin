"""Controllable presentation dependencies shared by routing and Cocoa tests."""

from unittest.mock import Mock

from PySide6.QtCore import QObject, Signal

from solin.controllers.output_surface_coordinator import OutputSurfaceCoordinator
from solin.core.scenes.model import VideoFormat


class SurfaceRuntime(QObject):
    engine_ready_changed = Signal(bool)
    operational_state_changed = Signal()
    desired_scenes_changed = Signal(object)
    document_changed = Signal(object)
    engine_error = Signal(str)
    window_target_failed = Signal(object)
    last_engine_error_code = ""
    native_window_routing_ready = True

    def __init__(self):
        super().__init__()
        self.document = Mock()
        self.document.output.return_value.video_format = VideoFormat()
        self.targets = ()
        self.updates = []

    def set_window_targets(self, targets):
        self.targets = targets
        self.updates.append(targets)


def start_routing(
    request, runtime, session, *, player=None, restore=None, notifications=None, supported=True,
):
    coordinator = OutputSurfaceCoordinator(
        session, runtime, notifications or Mock(), supported=supported,
    )
    request.addfinalizer(coordinator.close)
    coordinator.start(player, restore or Mock())
    return coordinator
