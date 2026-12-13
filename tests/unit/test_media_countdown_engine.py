from __future__ import annotations

from dataclasses import dataclass

import pytest
from PySide6.QtCore import QDate, QDateTime, QTime, QTimer, QTimeZone

from solin.controllers.media_countdown_engine import MediaCountdownEngine
from solin.controllers.timer_engine import TimerEngine
from solin.core.timer.models import MeetingSchedule, MeetingType, PartState, TimerPart


@dataclass
class _Clock:
    now: QDateTime

    def advance(self, milliseconds: int) -> None:
        self.now = self.now.addMSecs(milliseconds)


@pytest.fixture
def clock():
    return _Clock(QDateTime(QDate(2026, 6, 8), QTime(23, 59, 59), QTimeZone.utc()))


@pytest.fixture
def engine(clock, qt_object_owner, request):
    engine = MediaCountdownEngine(qt_object_owner, now=lambda: clock.now)
    request.addfinalizer(engine.shutdown)
    return engine


def _active(engine):
    return [timer for timer in engine.findChildren(QTimer) if timer.isActive()]


def test_deadline_crosses_midnight_and_reschedules_only_at_second_boundaries(engine, clock):
    changes = []
    engine.remaining_changed.connect(lambda run, value: changes.append((run, value)))
    target = clock.now.addSecs(900)
    clock.advance(3)
    assert engine.start(1, target) == 900
    timer, = _active(engine)
    assert timer.isSingleShot() and timer.interval() == 997

    clock.advance(996)
    timer.timeout.emit()
    assert timer.interval() == 1
    assert not changes
    clock.advance(1)
    timer.timeout.emit()
    assert timer.interval() == 1000
    clock.advance(3501)
    timer.timeout.emit()
    assert timer.interval() == 499
    clock.advance(-2000)
    timer.timeout.emit()
    assert changes == [(1, 899), (1, 896), (1, 898)]


def test_last_millisecond_and_late_expiry_preserve_full_final_phase(engine, clock):
    values, blinks, finished = [], [], []
    engine.remaining_changed.connect(lambda _, value: values.append(value))
    engine.blink_changed.connect(lambda _, on: blinks.append(on))
    engine.finished.connect(finished.append)
    assert engine.start(42, clock.now.addMSecs(1001)) == 2
    tick, = _active(engine)
    clock.advance(1000)
    tick.timeout.emit()
    assert values == [1] and tick.interval() == 1

    clock.advance(60_000)
    tick.timeout.emit()
    assert values == [1, 0]
    assert not blinks and not finished
    blink, close = sorted(_active(engine), key=lambda timer: timer.interval())
    assert blink.interval() == 400 and not blink.isSingleShot()
    assert close.interval() == 5000 and close.isSingleShot()
    for _ in range(12):
        blink.timeout.emit()
    assert blinks == [True, False] * 6
    close.timeout.emit()
    close.timeout.emit()
    blink.timeout.emit()
    assert finished == [42]
    assert len(blinks) == 12
    assert not _active(engine)


@pytest.mark.parametrize("seconds", [0, 86_400])
def test_cancel_is_silent_and_stale_timeouts_cannot_interfere_with_identical_restart(
    engine, clock, seconds,
):
    events = []
    engine.finished.connect(events.append)
    engine.remaining_changed.connect(lambda run, _: events.append(run))
    engine.blink_changed.connect(lambda run, _: events.append(run))
    target = clock.now.addSecs(seconds)
    assert engine.start(1, target) == seconds
    retired = _active(engine)
    engine.cancel()
    engine.cancel()
    assert not _active(engine)
    engine.start(2, target)
    clock.advance(1000)
    for timer in retired:
        timer.timeout.emit()
    assert not events
    assert engine.session_id == 2
    engine.shutdown()
    engine.shutdown()
    assert not _active(engine)
    with pytest.raises(RuntimeError):
        engine.start(3, target)


def test_meeting_timer_and_media_countdown_run_independently(engine, clock, qt_object_owner):
    meeting = TimerEngine(qt_object_owner)
    part = TimerPart("part", None, "Part", 300)
    meeting.set_schedule(MeetingSchedule("2026-06-08", MeetingType.MIDWEEK, [part]))
    assert meeting.start_part(part.id)
    assert engine.start(1, clock.now.addSecs(60)) == 60
    assert meeting.adjust_elapsed(part.id, 10)
    tick, = _active(engine)
    clock.advance(60_000)
    tick.timeout.emit()
    close, = [t for t in _active(engine) if t.isSingleShot()]
    close.timeout.emit()
    assert part.state is PartState.RUNNING
    assert meeting.snapshot().active_part_id == part.id
    assert engine.start(2, clock.now.addSecs(10)) == 10
    assert meeting.stop_part()
    assert engine.session_id == 2
