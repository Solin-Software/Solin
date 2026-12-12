from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QDateTime, QTimer

from solin.controllers.media_countdown_automation_controller import MediaCountdownAutomationController
from solin.controllers.media_countdown_engine import MediaCountdownEngine
from solin.controllers.program_content_controller import ProgramContentController
from solin.controllers.timer_projection_controller import (
    TimerProjectionContext,
    TimerProjectionController,
    TimerProjectionHandlers,
)
from solin.core.meetings.schedule import MIDWEEK, WEEKEND, MeetingSchedule, MeetingSlot
from solin.core.projection.application import ProjectionSession
from solin.core.timer.media_countdown_automation import (
    MediaCountdownAutomationConfig,
    MediaCountdownAutomationStatus,
)
from solin.core.timer.media_countdown_settings import MediaCountdownSettings
from solin.core.timer.models import MediaCountdownPresentation


class _NavigationStub:
    def __init__(self):
        self.stopped = 0

    def stop_browser_tab_projection(self):
        self.stopped += 1


class _ServiceStub:
    def __init__(self):
        self.stopped = 0

    def stop(self):
        self.stopped += 1


class _Display:
    def __init__(self):
        self.timers = []
        self.timer_updates = []
        self.blinks = []

    def update_timer(self, remaining, total):
        self.timer_updates.append((remaining, total))

    def set_timer_blink(self, on):
        self.blinks.append(on)


class _ProjectionBarStub(_Display):
    def activate_timer(self, target_dt, presentation, *, remaining, total):
        self.timers.append((target_dt, presentation, remaining, total))


class _ProjectionIntegrationsStub:
    def __init__(self):
        self.statuses = []

    def update_status(self, *args, **kwargs):
        self.statuses.append((args, kwargs))


class _ProjectionWindowStub(_Display):
    native_output_active = False

    def show_timer(self, remaining, total, presentation, *, session_id, blink_on):
        self.timers.append((remaining, total, presentation))
        if blink_on:
            self.blinks.append(True)


class _ProtectionStub:
    def __init__(self):
        self.locked = False
        self.automatic_projection_states = []

    def allow_manual_projection_change(self, *, notify=True):
        return not self.locked

    def allow_automatic_projection_change(self, *, projection_active):
        self.automatic_projection_states.append(projection_active)
        return not self.locked


class _WindowStub:
    def __init__(self):
        self.projection_session = ProjectionSession()
        self.projection_session.set_tab_projection_active(True)
        self._navigation = _NavigationStub()
        self.media_ctrl = _ServiceStub()
        self._ndi_service = _ServiceStub()
        self.proj_bar = _ProjectionBarStub()
        self.projection_playback = Mock()
        self._projection_integrations = _ProjectionIntegrationsStub()
        self.projection_session.set_state({"type": "video"})
        self.windows = [_ProjectionWindowStub(), _ProjectionWindowStub()]
        self.projection_session.projection_windows = self.windows
        self.playback_protection = _ProtectionStub()
        self.now = QDateTime.currentDateTime()
        self.stop = Mock(side_effect=self.projection_session.reset_state)

    def advance(self, seconds):
        self.now = self.now.addSecs(seconds)
        timer, = [t for t in self.engine.findChildren(QTimer) if t.isActive() and t.interval() <= 1000]
        timer.timeout.emit()

    def _qt_windows(self):
        return [host for host in self.windows if not host.native_output_active]


@pytest.fixture
def window(qt_object_owner, request):
    window = _WindowStub()
    window.engine = MediaCountdownEngine(qt_object_owner, now=lambda: window.now)
    window.controller = TimerProjectionController(
        TimerProjectionContext(
            projection_session=window.projection_session,
            projection_bar=window.proj_bar,
            projection_playback=window.projection_playback,
            media_controller=window.media_ctrl,
            ndi_service=window._ndi_service,
            projection_windows=window._qt_windows,
            has_native_output=lambda: any(host.native_output_active for host in window.windows),
            playback_protection=window.playback_protection,
            engine=window.engine,
        ),
        TimerProjectionHandlers(
            stop_projection=window.stop,
            stop_browser_tab_projection=(
                window._navigation.stop_browser_tab_projection
            ),
            update_projection_status=(
                window._projection_integrations.update_status
            ),
        ),
    )
    request.addfinalizer(window.controller.shutdown)
    return window


def test_start_timer_stops_active_sources_and_broadcasts_timer(window):
    controller = window.controller
    target_dt = window.now.addMSecs(15_500)

    controller.start_timer(target_dt, MediaCountdownPresentation.YEARLY_TEXT.value)

    assert window.projection_session.tab_projection_active is False
    assert window._navigation.stopped == 1
    assert window.media_ctrl.stopped == 1
    assert window._ndi_service.stopped == 1
    window.projection_playback.reset_projection.assert_called_once_with()
    assert window.proj_bar.timers == [
        (target_dt, MediaCountdownPresentation.YEARLY_TEXT, 16, 16)
    ]
    assert [projection_window.timers for projection_window in window.windows] == [
        [(16, 16, MediaCountdownPresentation.YEARLY_TEXT)],
        [(16, 16, MediaCountdownPresentation.YEARLY_TEXT)],
    ]
    assert window.projection_session.state == {
        "type": "timer",
        "title": "Timer",
        "target_dt": target_dt,
        "remaining": 16,
        "total": 16,
        "presentation": MediaCountdownPresentation.YEARLY_TEXT.value,
        "origin": "manual",
    }
    args, kwargs = window._projection_integrations.statuses[0]
    assert args[0] is True
    assert kwargs == {"auto_keys_media": False}


@pytest.mark.parametrize("failure", ["source", "bar", "status", "catch_up"])
def test_failed_start_never_confirms_automatic_countdown(window, failure):
    session = window.projection_session
    session.set_tab_projection_active(False)
    session.reset_state()
    accepted = []
    session.subscribe(lambda: accepted.append(session.state.get("occurrence_id")))
    broken = Mock(side_effect=RuntimeError("unavailable"))
    if failure == "source":
        window.media_ctrl.stop = broken
    elif failure == "bar":
        window.proj_bar.activate_timer = broken
    elif failure == "catch_up":
        window.proj_bar.activate_timer = lambda *args, **kwargs: window.advance(1)
        window.proj_bar.update_timer = broken
    else:
        window._projection_integrations.statuses = Mock(append=broken)

    assert not window.controller.start_automatic_timer(window.now.addSecs(60), "circular", "meeting")

    assert "meeting" not in accepted
    assert not session.has_active_projection()
    assert window.engine.session_id is None
    assert not any(t.isActive() for t in window.engine.findChildren(QTimer))


def test_start_cannot_reset_playback_installed_by_a_source_stop(window):
    session = window.projection_session
    window.media_ctrl.stop = lambda: session.set_state({"type": "obs_stream"})

    assert not window.controller.start_timer(window.now.addSecs(5), "circular")

    window.projection_playback.reset_projection.assert_not_called()
    assert window._ndi_service.stopped == 0
    assert session.state_type == "obs_stream"


def test_run_finished_during_preparation_is_not_published(window):
    def finish(*args, **kwargs):
        window.advance(1)
        close, = [t for t in window.engine.findChildren(QTimer) if t.isSingleShot()]
        close.timeout.emit()

    window.proj_bar.activate_timer = finish
    assert not window.controller.start_timer(window.now.addSecs(1), "circular")
    assert window.projection_session.state_type == "idle"
    window.stop.assert_called_once_with()


def test_failed_start_does_not_undo_a_reentrant_replacement(window):
    def replace(*args, **kwargs):
        window.projection_session.set_state({"type": "image"})
        raise RuntimeError("retired bar")

    window.proj_bar.activate_timer = replace
    assert not window.controller.start_timer(window.now.addSecs(60), "circular")
    assert window.projection_session.state_type == "image"
    assert window.engine.session_id is None
    window.stop.assert_not_called()


def test_unavailable_window_does_not_interrupt_healthy_outputs(window):
    broken, healthy = window.windows
    broken.show_timer = broken.update_timer = broken.set_timer_blink = Mock(
        side_effect=RuntimeError("window closed")
    )
    assert window.controller.start_timer(window.now.addSecs(1), "circular")
    window.advance(1)
    window.advance(0)
    assert healthy.timers == [(1, 1, MediaCountdownPresentation.CIRCULAR)]
    assert healthy.timer_updates == [(0, 1)]
    assert healthy.blinks == [True]
    assert window.projection_session.state["blink_on"]


def test_timer_projection_is_rejected_without_side_effects_when_locked(window):
    window.playback_protection.locked = True
    controller = window.controller
    target_dt = window.now.addSecs(60)

    controller.start_timer(target_dt, MediaCountdownPresentation.YEARLY_TEXT.value)

    assert window.projection_session.tab_projection_active is True
    assert window.projection_session.state == {"type": "video"}
    assert window._navigation.stopped == 0
    assert window.media_ctrl.stopped == 0
    assert window.proj_bar.timers == []
    window.projection_playback.reset_projection.assert_not_called()


@pytest.fixture
def idle_window(window):
    window.projection_session.set_tab_projection_active(False)
    window.projection_session.reset_state()
    return window


def test_automation_retries_when_the_only_window_rejects_the_countdown(idle_window, request):
    session = idle_window.projection_session
    idle_window.windows.pop()
    host, = idle_window.windows
    show_timer = host.show_timer
    host.show_timer = Mock(side_effect=RuntimeError("window unavailable"))
    now = datetime.fromtimestamp(idle_window.now.toSecsSinceEpoch(), timezone.utc)
    target = now + timedelta(minutes=5)
    settings, source, notifications = Mock(), Mock(), Mock()
    settings.load.return_value = MediaCountdownSettings(
        automation=MediaCountdownAutomationConfig(enabled=True, lead_seconds=600),
    )
    source.load.return_value = MeetingSchedule(
        MeetingSlot(MIDWEEK, target.weekday(), target.hour * 60 + target.minute),
        MeetingSlot(WEEKEND),
    )
    automation = MediaCountdownAutomationController(
        settings=settings, schedule_source=source, projection_session=session,
        playback_protection=idle_window.playback_protection, notifications=notifications,
        now_provider=lambda: now,
    )
    request.addfinalizer(automation.shutdown)
    automation.countdown_requested.connect(idle_window.controller.start_automatic_timer)
    automation.start()

    host.show_timer.assert_called_once()
    notifications.information.assert_not_called()
    assert automation.snapshot().status is MediaCountdownAutomationStatus.WAITING_FOR_PROJECTION
    assert idle_window.engine.session_id is None
    assert not session.has_active_projection()
    assert not idle_window._projection_integrations.statuses

    host.show_timer = show_timer
    automation.evaluate()
    assert automation.snapshot().active_automatic
    assert idle_window.engine.session_id == session.session_id
    assert len(host.timers) == 1
    notifications.information.assert_called_once()


@pytest.mark.parametrize("native", [False, True])
def test_automatic_start_accepts_one_healthy_route_when_another_fails(idle_window, native):
    session = idle_window.projection_session
    broken, healthy = idle_window.windows
    broken.show_timer = Mock(side_effect=RuntimeError("unavailable"))
    healthy.native_output_active = native

    assert idle_window.controller.start_automatic_timer(idle_window.now.addSecs(60), "circular", "meeting")

    assert session.state["occurrence_id"] == "meeting"
    assert len(healthy.timers) == (0 if native else 1)


def test_automatic_start_needs_an_output_but_manual_can_start_before_a_window_opens(idle_window):
    session = idle_window.projection_session
    idle_window.windows.clear()
    target = idle_window.now.addSecs(60)
    assert not idle_window.controller.start_automatic_timer(target, "circular", "meeting")
    assert not session.has_active_projection()
    assert idle_window.controller.start_timer(target, "circular")
    idle_window.advance(1)
    assert session.state["remaining"] == 59


def test_automatic_start_keeps_hosts_in_sync_when_setup_advances_the_clock(idle_window):
    session = idle_window.projection_session
    first, second = idle_window.windows
    show = first.show_timer

    def advance(*args, **kwargs):
        show(*args, **kwargs)
        idle_window.advance(1)

    first.show_timer = advance
    assert idle_window.controller.start_automatic_timer(idle_window.now.addSecs(60), "circular", "meeting")

    assert session.state["remaining"] == 59
    for host in (first, second):
        last_frame = host.timer_updates[-1] if host.timer_updates else host.timers[-1][:2]
        assert last_frame == (59, 60)


def test_automatic_window_failure_cannot_undo_a_reentrant_replacement(idle_window):
    session = idle_window.projection_session
    first, second = idle_window.windows

    def replace(*args, **kwargs):
        session.set_state({"type": "image"})
        raise RuntimeError("retired host")

    first.show_timer = replace
    assert not idle_window.controller.start_automatic_timer(idle_window.now.addSecs(60), "circular", "meeting")
    assert session.state_type == "image"
    assert not second.timers
    idle_window.stop.assert_not_called()


def test_detached_host_during_initial_update_does_not_block_healthy_output(idle_window):
    session = idle_window.projection_session
    broken, healthy = idle_window.windows
    broken.show_timer = lambda *args, **kwargs: idle_window.advance(1)
    broken.update_timer = Mock(side_effect=RuntimeError("closed"))

    assert idle_window.controller.start_automatic_timer(idle_window.now.addSecs(60), "circular", "meeting")
    assert session.state["remaining"] == 59
    assert healthy.timer_updates[-1] == (59, 60)


def test_automatic_start_cannot_accept_a_detached_host(idle_window):
    session = idle_window.projection_session
    idle_window.windows.pop()
    host, = idle_window.windows
    host.show_timer = lambda *args, **kwargs: idle_window.windows.clear()

    assert not idle_window.controller.start_automatic_timer(idle_window.now.addSecs(60), "circular", "meeting")
    assert not session.has_active_projection()


def test_automatic_timer_revalidates_policy_and_records_occurrence_origin(window):
    window.projection_session.set_tab_projection_active(False)
    window.projection_session.reset_state()
    controller = window.controller
    target_dt = window.now.addSecs(300)

    started = controller.start_automatic_timer(
        target_dt,
        MediaCountdownPresentation.CIRCULAR.value,
        "midweek:2026-06-08:19:30",
    )

    assert started is True
    assert window.playback_protection.automatic_projection_states == [False]
    assert window.projection_session.state == {
        "type": "timer",
        "title": "Timer",
        "target_dt": target_dt,
        "remaining": 300,
        "total": 300,
        "presentation": MediaCountdownPresentation.CIRCULAR.value,
        "origin": "automatic_countdown",
        "occurrence_id": "midweek:2026-06-08:19:30",
    }


def test_automatic_timer_never_replaces_an_active_operator_projection(window):
    controller = window.controller
    target_dt = window.now.addSecs(60)

    started = controller.start_automatic_timer(
        target_dt,
        MediaCountdownPresentation.CIRCULAR.value,
        "midweek:2026-06-08:19:30",
    )

    assert started is False
    assert window.playback_protection.automatic_projection_states == []
    assert window.projection_session.state == {"type": "video"}
    assert window.projection_session.tab_projection_active is True
    assert window.media_ctrl.stopped == 0
    assert window.proj_bar.timers == []
    window.projection_playback.reset_projection.assert_not_called()


def test_automatic_timer_has_no_side_effects_when_policy_changes_before_start(window):
    window.projection_session.set_tab_projection_active(False)
    window.projection_session.reset_state()
    window.playback_protection.locked = True
    controller = window.controller
    target_dt = window.now.addSecs(60)

    started = controller.start_automatic_timer(
        target_dt,
        MediaCountdownPresentation.CIRCULAR.value,
        "midweek:2026-06-08:19:30",
    )

    assert started is False
    assert window.playback_protection.automatic_projection_states == [False]
    assert window.projection_session.state == {"type": "idle"}
    assert window.media_ctrl.stopped == 0
    assert window.proj_bar.timers == []
    window.projection_playback.reset_projection.assert_not_called()


def test_automatic_timer_rejects_a_target_that_has_already_been_reached(window):
    controller = window.controller
    target_dt = window.now.addSecs(-1)

    started = controller.start_automatic_timer(
        target_dt,
        MediaCountdownPresentation.CIRCULAR.value,
        "midweek:2026-06-08:19:30",
    )

    assert started is False
    assert window.playback_protection.automatic_projection_states == []
    assert window.projection_session.state == {"type": "video"}
    assert window.proj_bar.timers == []
    window.projection_playback.reset_projection.assert_not_called()


def test_timer_update_and_blink_are_broadcast_to_all_projection_windows(window, request):
    frames = []
    epochs = []
    program = ProgramContentController(
        window.projection_session, Mock(), frames.append, lambda: ("", "", ""),
        media_epoch_sink=epochs.append, width=320, height=180,
    )
    request.addfinalizer(program.close)
    session = window.projection_session
    window.controller.start_timer(window.now.addSecs(30), "circular")
    identity = session.session_id, session.presentation_session_id
    window.advance(23)
    window.advance(7)
    zero = frames[-1]
    window.advance(0)
    assert frames[-1] != zero
    assert len(frames) == 4
    assert epochs == [session.presentation_session_id]

    for view in [window.proj_bar, *window.windows]:
        assert view.timer_updates == [(7, 30), (0, 30)]
        assert view.blinks == [True]
    assert session.state["remaining"] == 0
    assert session.state["total"] == 30
    assert session.state["blink_on"]
    assert (session.session_id, session.presentation_session_id) == identity


@pytest.mark.parametrize("during", ["preparation", "publication"])
def test_nested_tick_during_start_uses_latest_state(window, during):
    session = window.projection_session

    def reach_zero():
        window.advance(1)
        window.advance(0)

    if during == "preparation":
        activate = window.proj_bar.activate_timer

        def prepare(*args, **kwargs):
            activate(*args, **kwargs)
            reach_zero()

        window.proj_bar.activate_timer = prepare
    else:
        def on_publication():
            unsubscribe()
            reach_zero()

        unsubscribe = session.subscribe(on_publication, state_only=True)
    window.controller.start_timer(window.now.addSecs(1), "circular")

    assert session.state["remaining"] == 0 and session.state["blink_on"]
    assert window.proj_bar.timer_updates[-1] == (0, 1)
    assert window.proj_bar.blinks[-1]
    for view in window.windows:
        assert view.timers[-1][:2] == (0, 1)
        assert view.blinks[-1]


def test_nested_tick_during_update_cannot_rewind_a_display(window):
    session = window.projection_session
    window.controller.start_timer(window.now.addSecs(2), "circular")

    def advance_again():
        unsubscribe()
        window.advance(1)

    unsubscribe = session.subscribe(advance_again, state_only=True)
    window.advance(1)

    assert session.state["remaining"] == 0
    for view in [window.proj_bar, *window.windows]:
        assert view.timer_updates == [(0, 2)]


def test_replacement_during_zero_publication_never_receives_the_old_tick(window):
    controller = window.controller
    session = window.projection_session
    controller.start_timer(window.now.addSecs(30), "circular")

    def replace_at_zero():
        if session.state.get("remaining") == 0:
            session.set_state({"type": "image"})

    session.subscribe(replace_at_zero, state_only=True)
    window.advance(30)

    assert session.state_type == "image"
    assert all(not view.timer_updates for view in window.windows)
    assert not window.proj_bar.timer_updates
    assert window.engine.session_id is None
    window.stop.assert_not_called()


@pytest.mark.parametrize("source", ["video", "audio", "image", "browser", "obs_stream"])
def test_displacement_cancels_the_final_phase_without_stopping_media(window, source):
    window.controller.start_timer(window.now.addSecs(1), "circular")
    window.advance(1)
    timers = window.engine.findChildren(QTimer)
    replacement = {"type": "video", "is_audio": True} if source == "audio" else {"type": source}
    window.projection_session.set_state(replacement)

    for timer in timers:
        assert not timer.isActive()
        timer.timeout.emit()
    assert window.projection_session.state == replacement
    window.stop.assert_not_called()


def test_identical_reentrant_start_takes_ownership_before_first_presentation(window):
    session = window.projection_session
    target = window.now.addSecs(12)

    def restart():
        unsubscribe()
        window.controller.start_timer(target, "circular")

    unsubscribe = session.subscribe(restart, state_only=True)
    assert not window.controller.start_timer(target, "circular")
    assert all(len(view.timers) == 1 for view in window.windows)
    assert window.engine.session_id == session.session_id
    window.advance(1)
    assert window.proj_bar.timer_updates == [(11, 12)]


def test_natural_stop_may_synchronously_start_another_countdown(window):
    window.controller.start_timer(window.now.addSecs(1), "yearly_text")
    window.advance(1)
    old = window.engine.findChildren(QTimer)

    def on_change():
        if window.projection_session.state_type == "idle":
            window.controller.start_timer(window.now.addSecs(10), "circular")

    window.projection_session.subscribe(on_change)
    close, = [t for t in old if t.isSingleShot()]
    close.timeout.emit()
    for timer in old:
        timer.timeout.emit()
    window.stop.assert_called_once_with()
    window.advance(1)
    assert window.projection_session.state["remaining"] == 9
    assert not window.proj_bar.blinks


def test_profile_shutdown_invalidates_active_run_and_future_requests(window):
    window.controller.start_timer(window.now.addSecs(10), "circular")
    window.controller.shutdown()
    window.controller.shutdown()
    for timer in window.engine.findChildren(QTimer):
        assert not timer.isActive()
        timer.timeout.emit()
    window.projection_session.reset_state()
    target = window.now.addSecs(60)
    assert not window.controller.start_timer(target, "circular")
    assert not window.controller.start_automatic_timer(target, "circular", "occurrence")
    assert window.projection_session.state_type == "idle"
    window.stop.assert_not_called()
