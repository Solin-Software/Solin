"""One reading for every speaker display, independent of window geometry."""

from datetime import datetime
from functools import lru_cache
from math import ceil, floor

from PySide6.QtCore import QLocale
from PySide6.QtGui import QFont, QFontDatabase, QFontMetricsF

from .models import ClockConfig, ClockMode, Direction, PartState, PartTimerDisplay, TimerSnapshot

_DIGIT_FAMILIES = (
    "Roboto",
    "Calibri",
    "SF Pro Display",
    "SF Pro Text",
    "Helvetica Neue",
    "Tahoma",
    "Trebuchet MS",
    "Verdana",
    "Microsoft Sans Serif",
    "Arial",
    "Consolas",
)


def digit_font(family: str) -> QFont:
    font = QFont(family)
    font.setKerning(False)
    font.setWeight(QFont.Weight.DemiBold)
    font.setFeature(QFont.Tag("tnum"), 1)
    return font


@lru_cache(maxsize=1)
def digit_family() -> str:
    """Resolve once on first display. A requested tabular feature may be ignored."""
    available = set(QFontDatabase.families())
    for family in _DIGIT_FAMILIES:
        if family not in available:
            continue
        font = digit_font(family)
        # With kerning disabled, checking each digit avoids enumerating all times.
        for size in (100, 58, 72, 28):
            font.setPixelSize(size)
            metrics = QFontMetricsF(font)
            if len({metrics.horizontalAdvance(digit) for digit in "0123456789"}) != 1:
                break
        else:
            return family
    return QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont).family() or "monospace"


def display_seconds(timer: TimerSnapshot) -> int:
    """Civil-second ticks between part boundaries must not advance the part timer early."""
    seconds = timer.display_seconds()
    if timer.state is PartState.STOPPED:
        return round(seconds)
    return ceil(seconds) if timer.direction is Direction.DOWN else floor(seconds)


def clock_face(
    timer: TimerSnapshot, config: ClockConfig, locale: QLocale, *, preview: bool = False
) -> dict[str, object]:
    display = config.part_timer_display if timer.active and not preview else PartTimerDisplay.CLOCK
    face: dict[str, object] = {"display": display.value}
    if timer.active and (display != PartTimerDisplay.CLOCK or config.mode != ClockMode.DIGITAL):
        face["partId"] = timer.active_part_id
    if display != PartTimerDisplay.CLOCK:
        face.update(
            duration=display_seconds(timer),
            overrun=timer.overrun,
            direction=timer.direction.value,
        )
    if display == PartTimerDisplay.TIMER:
        return face

    face["mode"] = config.mode.value
    local = datetime.fromtimestamp(timer.wall_clock_epoch)
    # A compact readout also accompanies alerts over an analog dial.
    face["hour24"] = config.hour_format_24h
    hour = f"{local.hour:02}" if config.hour_format_24h else str(local.hour % 12 or 12)
    face["time"] = f"{hour}:{local.minute:02}"
    if config.show_seconds:
        face["seconds"] = f"{local.second:02}"
    if config.show_ampm and not config.hour_format_24h:
        face["period"] = locale.amText() if local.hour < 12 else locale.pmText()
    if config.mode != ClockMode.DIGITAL:
        minute = local.minute + local.second / 60
        # The arc runs from now to the deadline. A negative sweep marks overtime.
        sweep = 0.0
        if (
            timer.state == PartState.RUNNING
            and timer.planned_seconds > 0
            and abs(timer.remaining_seconds) < 3600
        ):
            sweep = timer.remaining_seconds / 10
        face.update(
            dialTime=f"{local.hour:02}:{local.minute:02}:{local.second:02}",
            style=config.analog_style.value,
            hourAngle=(local.hour % 12 + minute / 60) * 30,
            minuteAngle=minute * 6,
            secondAngle=local.second * 6,
            sweep=sweep,
        )
    return face
