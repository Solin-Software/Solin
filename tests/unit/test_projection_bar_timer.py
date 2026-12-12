from unittest.mock import Mock

import pytest

from solin.core.timer.models import MediaCountdownPresentation
from solin.widgets.projection.bar import ProjectionBar


@pytest.mark.parametrize(
    ("presentation", "expected"),
    [
        (MediaCountdownPresentation.YEARLY_TEXT, "00:59:59"),
        (MediaCountdownPresentation.CIRCULAR, "59:59"),
    ],
)
def test_bar_only_keeps_hour_field_for_yearly_text_presentation(presentation, expected):
    bar = ProjectionBar.__new__(ProjectionBar)
    bar._timer_presentation = presentation
    bar.timer_countdown_label = Mock()
    bar.window = Mock()
    bar.window.return_value.isMinimized.return_value = False

    bar.update_timer(3599, 5400)

    bar.timer_countdown_label.setText.assert_called_once_with(expected)
