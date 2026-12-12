from unittest.mock import Mock

import pytest

from solin.controllers.projection_stop_controller import (
    ProjectionStopContext,
    ProjectionStopController,
    ProjectionStopHandlers,
)
from solin.core.projection.application import ProjectionSession


class _NavigationStub:
    def __init__(self, raises=False, tab_requested=False):
        self.raises = raises
        self.tab_requested = tab_requested
        self.stopped = 0

    def has_browser_tab_projection(self):
        return self.tab_requested

    def stop_browser_tab_projection(self):
        self.stopped += 1
        if self.raises:
            raise RuntimeError("browser already gone")
        self.tab_requested = False


class _ServiceStub:
    def __init__(self):
        self.stopped = 0
        self.stopped_later = 0

    def stop(self):
        self.stopped += 1

    def stop_later(self):
        self.stopped_later += 1


class _ProjectionBarStub:
    def __init__(self):
        self.deactivated = 0

    def deactivate(self):
        self.deactivated += 1


class _ProjectionIntegrationsStub:
    def __init__(self):
        self.statuses = []

    def update_status(self, *args, **kwargs):
        self.statuses.append((args, kwargs))


class _LiveIntegrationsStub:
    def __init__(self):
        self.obs_active = []

    def set_obs_stream_active(self, active):
        self.obs_active.append(active)


class _ProjectionWindowStub:
    def __init__(self):
        self.cleared = 0

    def clear(self):
        self.cleared += 1


class _FloatingPreviewStub:
    def __init__(self):
        self.zoom_breaks = 0

    def trigger_zoom_break(self):
        self.zoom_breaks += 1


class _WindowStub:
    def __init__(
        self,
        *,
        state_type="image",
        tab_active=False,
        tab_requested=False,
        nav_raises=False,
        floating_preview=True,
    ):
        self.projection_session = ProjectionSession()
        self.projection_session.set_state({"type": state_type})
        self.projection_session.set_tab_projection_active(tab_active)
        self._navigation = _NavigationStub(raises=nav_raises, tab_requested=tab_requested)
        self.media_ctrl = _ServiceStub()
        self._ndi_service = _ServiceStub()
        self.proj_bar = _ProjectionBarStub()
        self.projection_playback = Mock()
        self._projection_integrations = _ProjectionIntegrationsStub()
        self._live_integrations = _LiveIntegrationsStub()
        self.windows = [_ProjectionWindowStub(), _ProjectionWindowStub()]
        self.projection_session.floating_preview_window = (
            _FloatingPreviewStub() if floating_preview else None
        )

    def _all_windows(self):
        return self.windows


def _controller(window):
    return ProjectionStopController(
        ProjectionStopContext(
            projection_session=window.projection_session,
            projection_bar=window.proj_bar,
            projection_playback=window.projection_playback,
            media_controller=window.media_ctrl,
            ndi_service=window._ndi_service,
            projection_windows=window._all_windows,
        ),
        ProjectionStopHandlers(
            has_browser_tab_projection=window._navigation.has_browser_tab_projection,
            stop_browser_tab_projection=(
                window._navigation.stop_browser_tab_projection
            ),
            update_projection_status=(
                window._projection_integrations.update_status
            ),
            set_obs_stream_active=window._live_integrations.set_obs_stream_active,
        ),
    )


def test_stop_any_clears_projection_without_replacing_floating_preview():
    window = _WindowStub(state_type="image", tab_active=True)
    controller = _controller(window)
    floating_preview = window.projection_session.floating_preview_window

    controller.stop_any()

    assert window.projection_session.tab_projection_active is False
    assert window._navigation.stopped == 1
    assert window.media_ctrl.stopped == 1
    window.projection_playback.reset_projection.assert_called_once_with()
    assert window._ndi_service.stopped == 1
    assert window._ndi_service.stopped_later == 0
    assert [projection_window.cleared for projection_window in window.windows] == [1, 1]
    assert window.proj_bar.deactivated == 1
    assert window.projection_session.state == {"type": "idle"}
    assert window._live_integrations.obs_active == [False]
    assert window.projection_session.floating_preview_window is floating_preview
    assert window.projection_session.floating_preview_window.zoom_breaks == 0
    assert window._projection_integrations.statuses == [
        ((False,), {"sync_obs": True})
    ]


def test_stop_cannot_reset_playback_installed_by_a_source_stop():
    window = _WindowStub(state_type="timer")
    session = window.projection_session
    window.media_ctrl.stop = lambda: session.set_state({"type": "obs_stream"})

    _controller(window).stop_any()

    window.projection_playback.reset_projection.assert_not_called()
    assert window._ndi_service.stopped == 0
    assert session.state_type == "obs_stream"


def test_detached_display_does_not_interrupt_other_teardown():
    window = _WindowStub(state_type="timer")
    window.windows[0].clear = Mock(side_effect=RuntimeError("closed"))
    window.proj_bar.deactivate = Mock(side_effect=RuntimeError("closed"))

    _controller(window).stop_any()

    assert window.windows[1].cleared == 1
    assert not window.projection_session.has_active_projection()


def test_broken_obs_indicator_cannot_leave_a_timer_active():
    window = _WindowStub(state_type="timer")
    window._live_integrations.set_obs_stream_active = Mock(side_effect=RuntimeError("closed"))
    controller = _controller(window)

    controller.stop_any()

    assert not controller.can_stop_projection()


def test_obs_indicator_cannot_reset_a_reentrant_replacement():
    window = _WindowStub(state_type="timer")
    session = window.projection_session
    window._live_integrations.set_obs_stream_active = lambda _: session.set_state({"type": "image"})

    _controller(window).stop_any()

    assert session.state_type == "image"


def test_timer_stop_preserves_stream_activated_by_an_idle_observer():
    window = _WindowStub(state_type="timer")
    session = window.projection_session
    controller = _controller(window)

    def start_stream():
        if session.state_type == "idle":
            session.set_state({"type": "obs_stream"})
            window._live_integrations.set_obs_stream_active(True)

    session.subscribe(start_stream)
    controller.stop_any()

    assert session.state_type == "obs_stream"
    assert window._live_integrations.obs_active[-1] is True


def test_stop_projection_uses_delayed_ndi_stop_for_obs_stream():
    window = _WindowStub(state_type="obs_stream")
    controller = _controller(window)

    controller.stop_projection()

    window.projection_playback.reset_projection.assert_called_once_with()
    assert window._ndi_service.stopped == 0
    assert window._ndi_service.stopped_later == 1
    assert window.projection_session.floating_preview_window.zoom_breaks == 0
    assert window._projection_integrations.statuses == [
        ((False,), {"sync_obs": False})
    ]


def test_stop_availability_distinguishes_pending_tab_capture_from_idle():
    window = _WindowStub(state_type="idle", tab_requested=True)
    controller = _controller(window)

    assert not window.projection_session.has_active_projection()
    assert controller.can_stop_projection()
    assert window._navigation.stopped == 0

    controller.stop_projection()

    assert window._navigation.stopped == 1
    assert not controller.can_stop_projection()


def test_stop_availability_includes_published_projection_without_a_pinned_tab():
    controller = _controller(_WindowStub(state_type="video"))

    assert controller.can_stop_projection()


def test_stop_projection_swallows_navigation_errors():
    window = _WindowStub(state_type="video", nav_raises=True)
    controller = _controller(window)

    controller.stop_projection()

    assert window._navigation.stopped == 1
    window.projection_playback.reset_projection.assert_called_once_with()
    assert window.projection_session.state == {"type": "idle"}


def test_stop_any_preserves_navigation_errors():
    window = _WindowStub(state_type="video", nav_raises=True)
    controller = _controller(window)

    with pytest.raises(RuntimeError):
        controller.stop_any()
    window.projection_playback.reset_projection.assert_not_called()


def test_projection_stop_controller_uses_explicit_dependencies():
    controller = _controller(_WindowStub())

    assert not hasattr(controller, "_window")
