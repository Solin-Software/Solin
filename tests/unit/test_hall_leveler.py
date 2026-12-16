from __future__ import annotations

import math

import pytest

from solin.core.scenes.hall_leveler import (
    MAX_GAIN_DB,
    START_GAIN_DB,
    TARGET_DB,
    TICK_S,
    LevelController,
    LevelSettings,
    mean_db,
)


def run(controller: LevelController, source_db: float, seconds: float) -> float:
    """Feed a steady source level (before the gain) for some time; the output follows the gain."""

    for _ in range(round(seconds / TICK_S)):
        controller.tick(source_db + controller.gain_db)
    return controller.gain_db


def settle(controller: LevelController, noise_db: float = -70.0) -> None:
    run(controller, noise_db, 2)  # the room's noise before anyone speaks


def test_quiet_talks_are_brought_up_to_the_target():
    controller = LevelController()
    settle(controller)
    gain = run(controller, -38.0, 60)
    assert -38.0 + gain == pytest.approx(TARGET_DB, abs=1.0)


def test_the_gain_rises_slowly():
    controller = LevelController()
    settle(controller)
    gain = run(controller, -40.0, 3)
    assert gain - START_GAIN_DB <= 3.1  # about 1 dB per second


def test_loud_talks_are_brought_down_faster():
    controller = LevelController(gain_db=12.0)
    settle(controller)
    gain = run(controller, -14.0, 2)
    assert gain < 12.0 - 6.0


def test_pauses_and_room_noise_hold_the_gain():
    controller = LevelController()
    settle(controller, -65.0)
    run(controller, -38.0, 10)
    before = controller.gain_db
    assert run(controller, -64.0, 30) == before  # a long pause: noise is never boosted
    assert controller.tick(float("-inf")) == before  # silence: hold


def test_the_boost_is_capped():
    controller = LevelController()
    settle(controller, -80.0)
    assert run(controller, -55.0, 120) == MAX_GAIN_DB


def test_noise_alone_never_moves_the_gain():
    controller = LevelController()
    assert run(controller, -70.0, 60) == START_GAIN_DB


def test_level_settings_parse():
    assert LevelSettings.parse("fixed", "12") == LevelSettings("fixed", 12.0)
    assert LevelSettings.parse("nonsense") == LevelSettings("auto", 0.0)
    assert LevelSettings.parse("fixed", 99).boost_db == MAX_GAIN_DB
    assert LevelSettings.parse("off", "x") == LevelSettings("off", 0.0)


def test_mean_db_is_a_power_mean():
    assert mean_db([-20.0, -20.0]) == pytest.approx(-20.0)
    assert mean_db([-20.0, float("-inf")]) == pytest.approx(-20.0 - 10 * math.log10(2))
    assert mean_db([]) == float("-inf")
