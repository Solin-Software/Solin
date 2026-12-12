"""Tests for the countdown time helper."""

import pytest

from solin.core.foundation.time_utils import ceil_remaining_seconds


@pytest.mark.parametrize(
    ("milliseconds", "seconds"),
    [(900_000, 900), (899_500, 900), (1001, 2), (1000, 1), (1, 1), (0, 0), (-5000, 0)],
)
def test_countdown_rounds_up_until_expiry(milliseconds, seconds):
    assert ceil_remaining_seconds(milliseconds) == seconds
