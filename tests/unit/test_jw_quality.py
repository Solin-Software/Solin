import pytest

from solin.core.jw.quality import choose_height


@pytest.mark.parametrize(
    ("available", "preferred", "expected"),
    [
        ([], 720, 0),
        ([0, -1], 720, 0),
        ([360, 720, 1080], 720, 720),
        ([1080, 180, 480, 360], 720, 480),
        ([1080, 720, 480], 360, 480),
        ([0, 1440, 2160], 1080, 1440),
    ],
)
def test_choose_height_from_a_single_pass_over_available_variants(available, preferred, expected):
    assert choose_height(iter(available), preferred) == expected
