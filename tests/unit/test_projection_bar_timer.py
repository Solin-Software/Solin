from __future__ import annotations

from solin.core.timer.models import MediaCountdownPresentation
from solin.widgets.projection.bar import ProjectionBar


class _Label:
    def __init__(self) -> None:
        self.text = ""

    def setText(self, text: str) -> None:
        self.text = text


class _Timer:
    def __init__(self) -> None:
        self.stop_count = 0

    def stop(self) -> None:
        self.stop_count += 1


class _Signal:
    def __init__(self) -> None:
        self.emit_count = 0

    def emit(self) -> None:
        self.emit_count += 1


def _timer_bar(presentation: MediaCountdownPresentation) -> ProjectionBar:
    bar = ProjectionBar.__new__(ProjectionBar)
    bar._timer_presentation = presentation
    bar._timer_total_secs = 90
    bar.timer_countdown_label = _Label()
    return bar


def test_bar_label_only_keeps_hour_field_for_yearly_text_presentation():
    yearly_bar = _timer_bar(MediaCountdownPresentation.YEARLY_TEXT)
    yearly_bar._timer_total_secs = 90 * 60
    circular_bar = _timer_bar(MediaCountdownPresentation.CIRCULAR)
    circular_bar._timer_total_secs = 90 * 60

    yearly_bar._update_timer_bar_label(59 * 60 + 59)
    circular_bar._update_timer_bar_label(59 * 60 + 59)

    assert yearly_bar.timer_countdown_label.text == "00:59:59"
    assert circular_bar.timer_countdown_label.text == "59:59"


def test_entering_image_mode_stops_timer_before_switching_preview_content():
    bar = ProjectionBar.__new__(ProjectionBar)
    bar._mode = "timer"
    stopped = []
    bar._stop_timer_internals = lambda: stopped.append(True)

    bar._enter_mode("image")

    assert stopped == [True]
    assert bar._mode == "image"


def test_stopping_timer_cancels_pending_auto_close():
    bar = _timer_bar(MediaCountdownPresentation.CIRCULAR)
    bar._timer_tick = _Timer()
    bar._timer_blink_timer = _Timer()
    bar._timer_auto_close = _Timer()
    bar._timer_target = object()
    bar._blink_on = True

    bar._stop_timer_internals()

    assert bar._timer_auto_close.stop_count == 1
    assert bar._timer_target is None
    assert bar._timer_presentation is None


def test_stale_timer_auto_close_cannot_stop_new_content():
    bar = _timer_bar(MediaCountdownPresentation.CIRCULAR)
    bar._mode = "image"
    bar._timer_blink_timer = _Timer()
    bar.stop_requested = _Signal()

    bar._auto_close_timer()

    assert bar._timer_blink_timer.stop_count == 0
    assert bar.stop_requested.emit_count == 0
