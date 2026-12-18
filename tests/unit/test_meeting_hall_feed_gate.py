"""The hall feed is muted in the meeting while media plays.

Media reaches the meeting directly; a mixer that returns its main mix to the computer
sends it back through the hall feed as well, late by the hall delay, so attendees
heard every video twice.
"""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest

from solin.core.scenes import libobs_meeting_output as meeting_output
from solin.core.scenes.libobs_media_source import STATE_BUFFERING, STATE_PAUSED, STATE_PLAYING, STATE_STOPPED
from solin.core.scenes.libobs_meeting_output import HallFeedGate, LibobsMeetingOutput
from solin.core.scenes.libobs_sidecar import LibobsSidecarEngine


def test_gate_mutes_at_once_and_opens_after_the_release_time():
    gate = HallFeedGate(release_s=0.5)
    assert gate.update(False, 0.0) is False
    assert gate.update(True, 1.0) is True
    # Media stopped: the end of it is still coming back through the delayed hall feed.
    assert gate.update(False, 2.0) is True
    assert gate.update(False, 2.25) is True
    assert gate.update(False, 2.5) is False


def test_media_playing_again_during_the_release_restarts_it():
    gate = HallFeedGate(release_s=1.0)
    gate.update(True, 0.0)
    gate.update(False, 1.0)
    gate.update(True, 1.5)
    assert gate.update(False, 2.0) is True
    assert gate.update(False, 2.9) is True
    assert gate.update(False, 3.0) is False


class _GatedOutput(LibobsMeetingOutput):
    """The meeting output without libobs: records the hall feed's mute state."""

    def __init__(self) -> None:
        super().__init__(runtime=SimpleNamespace())
        self._hall_feed = object()
        self.muted: list[bool] = []
        self.changed = threading.Condition()

    def _set_hall_feed_muted(self, muted: bool) -> bool:
        with self.changed:
            self.muted.append(muted)
            self.changed.notify_all()
        return True

    def wait_for(self, states: list[bool]) -> None:
        with self.changed:
            assert self.changed.wait_for(lambda: self.muted == states, timeout=3.0), self.muted


@pytest.fixture
def output(monkeypatch):
    monkeypatch.setattr(meeting_output, "_GATE_INTERVAL_S", 0.01)
    gated = _GatedOutput()
    yield gated
    gated._stop_gate()


def test_output_mutes_the_hall_feed_while_media_plays(output):
    output._start_gate(HallFeedGate(release_s=0.1))
    output.set_media_playing(True)
    output.wait_for([True])
    output.set_media_playing(False)
    output.wait_for([True, False])


def test_a_media_poller_that_stops_reporting_does_not_leave_the_hall_muted(output, monkeypatch):
    monkeypatch.setattr(meeting_output, "_MEDIA_REPORT_STALE_S", 0.2)
    output._start_gate(HallFeedGate(release_s=0.0))
    output.set_media_playing(True)
    output.wait_for([True, False])


def test_stopping_the_output_unmutes_the_hall_feed(output):
    output._start_gate(HallFeedGate(release_s=10.0))
    output.set_media_playing(True)
    output.wait_for([True])
    output._stop_gate()
    assert output.muted == [True, False]


def test_without_a_hall_feed_nothing_is_muted():
    output = LibobsMeetingOutput(runtime=SimpleNamespace())
    assert output._set_hall_feed_muted(True) is False


def _media(state: int, volume: int = 100) -> SimpleNamespace:
    return SimpleNamespace(source=object(), state=state, volume_percent=volume)


@pytest.mark.parametrize(("foreground", "background", "playing"), [
    (None, None, False),
    (_media(STATE_PLAYING), None, True),
    (_media(STATE_BUFFERING), None, True),
    (_media(STATE_PAUSED), None, False),
    (_media(STATE_STOPPED), _media(STATE_PLAYING), True),   # background music
    (_media(STATE_PLAYING, volume=0), None, False),         # a silenced video sends nothing twice
    (SimpleNamespace(source=None, state=STATE_PLAYING, volume_percent=100), None, False),
])
def test_sidecar_reports_media_that_is_heard(foreground, background, playing):
    engine = LibobsSidecarEngine.__new__(LibobsSidecarEngine)
    engine._media_source = foreground
    engine._bg_media_source = background
    assert engine._media_playing() is playing


def test_sidecar_reports_to_the_meeting_output_and_clears_when_media_closes():
    engine = LibobsSidecarEngine.__new__(LibobsSidecarEngine)
    reports: list[bool] = []
    engine._meeting_output = SimpleNamespace(set_media_playing=reports.append)
    engine._media_poll_stop = threading.Event()
    engine._media_poller = None
    engine._report_media_to_meeting(True)
    engine._stop_media_poller()
    assert reports == [True, False]


def test_media_reports_are_stamped(monkeypatch):
    output = LibobsMeetingOutput(runtime=SimpleNamespace())
    output.set_media_playing(True)
    assert output._media_is_playing(time.monotonic())
    assert not output._media_is_playing(time.monotonic() + meeting_output._MEDIA_REPORT_STALE_S + 1)
