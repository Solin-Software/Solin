from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta

import pytest
from PySide6.QtCore import QObject, QPointF, QRectF, QSize, Qt
from PySide6.QtQuick import QQuickItem
from PySide6.QtWidgets import QPushButton

from solin.core.meetings.content_policy import MeetingContentPolicy
from solin.core.meetings.meeting_weeks import selectable_meeting_weeks
from solin.ui.qml import loader
from solin.ui.qml.load_failure import QmlPageLoadFailure
from solin.ui.qml.meeting_overview import MeetingOverviewPage
from tests._qt import dispose_widget, key_click, mouse_click, show_and_activate, wait_until
from tests.integration.test_meeting_destinations import _seed, profile as profile


def _assert_overview_loaded(overview: MeetingOverviewPage) -> None:
    handle = overview.qml_load_handle
    wait_until(lambda: handle.is_terminal, description="meeting overview QML load")
    assert overview.rootObject() is not None, handle.failure_message
    assert overview.rootObject().objectName() == "meetingsOverview"


@pytest.fixture
def mount_overview(profile):
    def mount():
        page = profile.mount_page()
        size = QSize(720, 600)
        page.resize(size)
        show_and_activate(profile.owner, size=size)
        overview = page._overview
        _assert_overview_loaded(overview)
        return page, overview

    return mount


@pytest.fixture
def picker_overview(request):
    def mount(locale):
        today = date(2026, 1, 26)
        overview = MeetingOverviewPage()
        request.addfinalizer(lambda: dispose_widget(overview))
        request.addfinalizer(overview.cleanup)
        bridge = overview.bridge

        def select_week(monday):
            bridge.set_week(monday, today=today, locale=locale)

        bridge.week_requested.connect(select_week)
        select_week(today)
        overview.qml_load_handle.start()
        _assert_overview_loaded(overview)
        show_and_activate(overview, size=QSize(720, 600))
        return overview, today

    return mount


def _find_item(item: QQuickItem, name: str) -> QQuickItem | None:
    if item.objectName() == name:
        return item
    # Repeater delegates and the popup live in the visual tree.
    for child in item.childItems():
        result = _find_item(child, name)
        if result is not None:
            return result
    return None


def _item(overview: MeetingOverviewPage, name: str) -> QQuickItem:
    result = _find_item(overview.quickWindow().contentItem(), name)
    assert result is not None, name
    return result


def _click(overview: MeetingOverviewPage, item: QQuickItem, *, x_fraction: float = 0.5) -> None:
    center = item.mapToScene(QPointF(item.width() * x_fraction, item.height() / 2))
    assert overview.rect().contains(center.toPoint()), (item.objectName(), center)
    mouse_click(overview, Qt.MouseButton.LeftButton, pos=center.toPoint())


def _focus(overview: MeetingOverviewPage, item: QQuickItem) -> None:
    overview.setFocus()
    item.forceActiveFocus()
    wait_until(item.hasActiveFocus, description=f"focus on {item.objectName()}")


def _card(overview: MeetingOverviewPage, kind: str) -> dict:
    model = overview.bridge.cards
    roles = {bytes(name).decode(): role for role, name in model.roleNames().items()}
    for row in range(model.rowCount()):
        index = model.index(row, 0)
        if model.data(index, roles["kind"]) == kind:
            return {name: model.data(index, role) for name, role in roles.items()}
    pytest.fail(f"No card for {kind}")


def _scene_rect(item: QQuickItem) -> QRectF:
    return item.mapRectToScene(QRectF(0, 0, item.width(), item.height()))


def _open_picker(overview: MeetingOverviewPage, popup: QObject) -> QRectF:
    button = _item(overview, "meetingWeekDateButton")
    _click(overview, button)
    wait_until(lambda: popup.property("opened"), description="week picker open")
    bounds = _scene_rect(popup.property("contentItem"))
    assert bounds.isValid()
    assert _scene_rect(overview.rootObject()).contains(bounds)
    assert bounds.left() <= _scene_rect(button).center().x() <= bounds.right()
    return bounds


@pytest.mark.parametrize("locale", ["en_US", "pt_BR"])
def test_week_picker_position_is_stable_across_three_months(picker_overview, locale):
    overview, today = picker_overview(locale)
    bridge = overview.bridge
    weeks = selectable_meeting_weeks(today)
    assert len({week.month for week in weeks}) == 3
    popup = overview.rootObject().findChild(QObject, "meetingWeekPicker")
    assert popup is not None

    bounds = _open_picker(overview, popup)
    positions = [
        _scene_rect(_item(overview, f"meetingWeekOption-{week.isoformat()}")).center()
        for week in weeks
    ]
    left, right = positions[:4], positions[4:]
    assert left[0].x() < right[0].x()
    for column in (left, right):
        assert [point.x() for point in column] == pytest.approx([column[0].x()] * len(column))
        assert all(first.y() < second.y() for first, second in zip(column, column[1:], strict=False))
    assert [point.y() for point in left] == pytest.approx([point.y() for point in right])

    labels = {row["key"]: row["label"] for row in bridge.weeks}
    content = popup.property("contentItem")
    for week in (weeks[-1], weeks[0]):
        key = week.isoformat()
        option = _item(overview, f"meetingWeekOption-{key}")
        assert option.property("text") == labels[key]
        wait_until(
            lambda option=option: _scene_rect(content).contains(_scene_rect(option).center()),
            description=lambda option=option: (
                f"{option.objectName()} inside the popup: option={_scene_rect(option)}, "
                f"contents={_scene_rect(content)}"
            ),
        )
        _click(overview, option)
        wait_until(lambda: not popup.property("visible"), description="week picker closed")
        assert bridge.selectedWeek == key
        reopened = _open_picker(overview, popup)
        assert reopened.x() == pytest.approx(bounds.x(), abs=1)
        assert reopened.y() == pytest.approx(bounds.y(), abs=1)


def test_week_controls_stop_at_window_edges_and_return_home(profile, mount_overview):
    next_monday = profile.monday + timedelta(weeks=1)
    _seed(profile, profile.monday)
    _seed(profile, next_monday, "wt")
    _, overview = mount_overview()
    bridge = overview.bridge
    weeks = selectable_meeting_weeks(profile.monday)
    assert [week["key"] for week in bridge.weeks] == [week.isoformat() for week in weeks]
    assert [week["key"] for week in bridge.weeks if week["current"]] == [profile.monday.isoformat()]
    assert bridge.isCurrentWeek
    bridge.selectWeek("invalid")
    assert bridge.selectedWeek == profile.monday.isoformat()

    for edge, direction, enabled in (
        (weeks[0], "Previous", "canGoPrevious"),
        (weeks[-1], "Next", "canGoNext"),
    ):
        bridge.selectWeek(edge.isoformat())
        assert bridge.selectedWeek == edge.isoformat()
        button = _item(overview, f"meetingWeek{direction}Button")
        assert not getattr(bridge, enabled)
        assert not button.isEnabled()
        _click(overview, button)
        assert bridge.selectedWeek == edge.isoformat()

    _click(overview, _item(overview, "meetingWeekHomeButton"))
    assert bridge.selectedWeek == profile.monday.isoformat()
    assert bridge.isCurrentWeek
    assert _card(overview, "mwb")["cardState"] == "ready"
    _click(overview, _item(overview, "meetingWeekNextButton"))
    assert bridge.selectedWeek == next_monday.isoformat()
    assert _card(overview, "wt")["cardState"] == "ready"
    assert _card(overview, "mwb")["cardState"] == "download"
    _click(overview, _item(overview, "meetingWeekPreviousButton"))
    assert bridge.isCurrentWeek
    assert _card(overview, "mwb")["cardState"] == "ready"


def test_week_picker_keyboard_selects_and_escapes(picker_overview):
    overview, today = picker_overview("en_US")
    bridge = overview.bridge
    popup = overview.rootObject().findChild(QObject, "meetingWeekPicker")
    assert popup is not None
    date_button = _item(overview, "meetingWeekDateButton")
    _focus(overview, date_button)

    key_click(overview, Qt.Key.Key_Return)
    wait_until(lambda: popup.property("opened"), description="keyboard opens week picker")
    key_click(overview, Qt.Key.Key_Escape)
    wait_until(lambda: not popup.property("visible"), description="Escape closes week picker")
    assert bridge.selectedWeek == today.isoformat()
    wait_until(date_button.hasActiveFocus, description="focus returns to the date button")

    key_click(overview, Qt.Key.Key_Space)
    wait_until(lambda: popup.property("opened"), description="keyboard reopens week picker")
    weeks = selectable_meeting_weeks(today)
    first_week = weeks[0].isoformat()
    key_click(overview, Qt.Key.Key_Home)
    option = _item(overview, f"meetingWeekOption-{first_week}")
    wait_until(option.hasActiveFocus, description="Home focuses the first week")
    key_click(overview, Qt.Key.Key_Down)
    second_week = _item(overview, f"meetingWeekOption-{weeks[1].isoformat()}")
    wait_until(second_week.hasActiveFocus, description="Down focuses the next week in the left column")
    key_click(overview, Qt.Key.Key_Right)
    selected_week = weeks[5].isoformat()
    other_column = _item(overview, f"meetingWeekOption-{selected_week}")
    wait_until(other_column.hasActiveFocus, description="Right focuses the same row in the right column")
    key_click(overview, Qt.Key.Key_Return)
    wait_until(lambda: not popup.property("visible"), description="keyboard commits selection")
    assert bridge.selectedWeek == selected_week


@pytest.mark.parametrize("x_fraction", [0.1, 0.5, 0.9], ids=["cover", "body", "trailing"])
def test_clicking_across_the_card_opens_the_saved_meeting(profile, mount_overview, x_fraction):
    _seed(profile, profile.monday)
    page, overview = mount_overview()
    wait_until(lambda: _card(overview, "mwb")["cardState"] == "ready", description="saved meeting")

    _click(overview, _item(overview, "meetingCard-mwb"), x_fraction=x_fraction)

    detail = page._stack.currentWidget()
    assert detail is not overview
    assert detail.controller is profile.controllers[0]


@pytest.mark.parametrize("key", [Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space])
def test_keyboard_prepares_only_the_absent_meeting(profile, mount_overview, key):
    page, overview = mount_overview()
    card = _item(overview, "meetingCard-wt")
    assert _card(overview, "wt")["cardState"] == "download"
    _focus(overview, card)

    key_click(overview, key)

    wait_until(lambda: bool(profile.publications.loads), description="manual meeting download")
    assert [load["content_request"].publications for load in profile.publications.loads] == [{"wt"}]
    assert _card(overview, "wt")["cardState"] == "loading"
    assert _card(overview, "mwb")["cardState"] == "download"
    assert page._stack.currentWidget() is overview

    key_click(overview, key)
    assert len(profile.publications.loads) == 1


@pytest.mark.parametrize("action", ["update", "repair"])
@pytest.mark.parametrize("key", [None, Qt.Key.Key_Return, Qt.Key.Key_Space], ids=["mouse", "enter", "space"])
def test_maintenance_does_not_activate_the_card(profile, mount_overview, monkeypatch, action, key):
    _seed(profile, profile.monday)
    preparation = profile.destinations.preparation
    monkeypatch.setattr(
        preparation, "_policy", MeetingContentPolicy(auto_update=False, auto_recover_images=False)
    )
    original_state = preparation.state

    def state(week_key, kind):
        result = original_state(week_key, kind)
        if kind == "mwb":
            return replace(result, refreshing=False, update_available=True, repair_required=True)
        return result

    requests = []
    monkeypatch.setattr(preparation, "state", state)
    monkeypatch.setattr(
        preparation,
        "prepare_meeting",
        lambda week, kind, *, force=False: requests.append(("update", week.monday, kind, force)),
    )
    monkeypatch.setattr(
        preparation,
        "repair_meeting",
        lambda week, kind: requests.append(("repair", week.monday, kind, False)),
    )
    page, overview = mount_overview()
    row = _card(overview, "mwb")
    assert row["canUpdate"] and row["canRepair"]

    button = _item(overview, f"meeting{action.title()}-mwb")
    if key is None:
        _click(overview, button)
    else:
        _focus(overview, button)
        key_click(overview, key)

    assert requests == [(action, profile.monday, "mwb", action == "update")]
    assert page._stack.currentWidget() is overview
    assert not profile.controllers


def test_qml_load_failure_can_be_retried_from_the_native_fallback(profile, monkeypatch):
    configure_import_root = loader._configure_import_root

    def fail_once(*args, **kwargs):
        monkeypatch.setattr(loader, "_configure_import_root", configure_import_root)
        raise RuntimeError("Injected overview QML load failure")

    monkeypatch.setattr(loader, "_configure_import_root", fail_once)
    page = profile.mount_page(await_snapshots=False)
    assert page._overview.rootObject() is None
    fallback = page._stack.currentWidget()
    assert isinstance(fallback, QmlPageLoadFailure)

    size = QSize(720, 600)
    page.resize(size)
    show_and_activate(profile.owner, size=size)
    retry = fallback.findChild(QPushButton)
    assert retry is not None and retry.isEnabled() and retry.isVisible()
    mouse_click(retry, Qt.MouseButton.LeftButton, pos=retry.rect().center())

    wait_until(
        lambda: page._stack.currentWidget() is page._overview,
        description="overview replaces the error fallback after retry",
    )
    _assert_overview_loaded(page._overview)
    assert page._overview.bridge.selectedWeek == profile.monday.isoformat()
