from inspect import getsource

from solin.widgets.meetings.visuals import MEETING_SECTION_ICONS
from solin.widgets.meetings.widget import _MemorialDetailView
from tests._paths import REPO_ROOT


def test_meeting_section_icons_stay_embedded_in_python():
    assert set(MEETING_SECTION_ICONS) == {"tgw", "ayfm", "lac"}
    assert all(svg.startswith("<svg") for svg, _size in MEETING_SECTION_ICONS.values())


def test_memorial_qml_pointer_bridge_remains_wired():
    source = getsource(_MemorialDetailView)
    assert "controller.pointerEntered.connect(self.begin_qml_pointer_cursor)" in source
    assert "controller.pointerExited.connect(self.end_qml_pointer_cursor)" in source
    assert "QmlPointerCursorState(self.qml_widget)" in source
    assert "controller.pointerCursorEntered.connect(" in source
    assert "controller.pointerCursorExited.connect(" in source


def test_meeting_details_use_the_shared_tree_model():
    assert not (
        REPO_ROOT / "src" / "solin" / "widgets" / "meetings" / "detail_model.py"
    ).exists()
