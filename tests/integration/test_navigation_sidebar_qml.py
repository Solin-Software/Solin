from __future__ import annotations

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QSize, Qt
from PySide6.QtGui import QAccessible, QColor, QHelpEvent, QTextDocument
from PySide6.QtWidgets import QApplication, QToolTip, QWidget

from solin.controllers.main_window_nav import NAV_ITEMS, SWITCH_PROFILE_SOURCE
from solin.styles.theme import activate_theme, current_theme
from solin.ui.helpers import avatar_colors, initials
from solin.ui.shell_metrics import NAVIGATION_PANEL_WIDTH, NAVIGATION_RAIL_WIDTH
from solin.widgets.navigation_sidebar import NavigationSidebar
from tests._qt import (
    dispatch_mouse_move, dispose_widget, key_click, mouse_click, mouse_drag, mouse_move, show_and_activate,
    wait_for_geometry, wait_until,
)


@pytest.fixture
def panel(request):
    window = QWidget()
    request.addfinalizer(lambda: dispose_widget(window))
    translations = {}
    widget = NavigationSidebar(
        window,
        active_profile_id="meeting-hall",
        active_profile_name="Meeting Hall",
        translate=lambda source: translations.get(source, source),
    )
    widget.resize(NAVIGATION_RAIL_WIDTH, 550)
    show_and_activate(window, size=QSize(360, 550))
    return widget, translations


def _descendants(item):
    for child in item.childItems():
        yield child
        yield from _descendants(child)


def _actions(widget):
    return [
        item for item in _descendants(widget.root_item()) if item.inherits("QQuickAbstractButton")
    ]


def _center(item):
    return item.mapToScene(QPointF(item.width() / 2, item.height() / 2)).toPoint()


def _visible_text(action):
    return [
        item.property("text") for item in _descendants(action)
        if item.isVisible() and item.property("text")
    ]


def _bounds(item):
    return item.mapRectToScene(item.boundingRect())


def _pixel(widget, point):
    return widget.grab(QRect(point, QSize(1, 1))).toImage().pixelColor(0, 0)


def _scroll_controls(widget):
    items = list(_descendants(widget.root_item()))
    return (
        next(item for item in items if item.inherits("QQuickFlickable")),
        next(item for item in items if item.inherits("QQuickScrollBar")),
    )


def _thumb_shown(bar):
    thumb = bar.property("contentItem")
    return bar.isVisible() and bar.opacity() > 0 and thumb.isVisible() and thumb.opacity() > 0


def test_navigation_hover_fills_each_row_at_both_widths(panel):
    widget, _ = panel
    actions = sorted(_actions(widget), key=lambda action: _bounds(action).top())
    collapsed = [_bounds(action) for action in actions]
    hover = QColor(current_theme().palette.surface_hover)
    for width in (NAVIGATION_RAIL_WIDTH, NAVIGATION_PANEL_WIDTH):
        widget.resize(width, widget.height())
        widget.set_overlay_active(width == NAVIGATION_PANEL_WIDTH)
        wait_until(lambda width=width: widget.root_item().width() == width, description="panel width")
        for action, original in zip(actions, collapsed, strict=True):
            rect = _bounds(action)
            assert rect.top() == original.top()
            assert rect.height() == original.height()
            assert rect.left() == 0
            assert rect.right() == width - 1  # Drawer divider

        first, second = actions[:2]
        rect = _bounds(first)
        assert rect.bottom() == _bounds(second).top()
        corner = QPoint(int(rect.right()) - 1, int(rect.bottom()) - 1)
        dispatch_mouse_move(widget, corner)
        assert first.property("hovered")
        wait_until(
            lambda corner=corner: _pixel(widget, corner) == hover,
            description="hover to paint the entire row",
        )


def test_scrollbar_stays_hidden_when_all_destinations_fit(panel):
    widget, _ = panel
    viewport, bar = _scroll_controls(widget)
    assert viewport.height() >= viewport.property("contentHeight")
    widget.focus_current()
    mouse_move(widget, _center(widget.quick_window().activeFocusItem()))
    assert not _thumb_shown(bar)


@pytest.mark.parametrize("width", [NAVIGATION_RAIL_WIDTH, NAVIGATION_PANEL_WIDTH])
def test_scrollbar_uses_its_own_channel_and_reaches_both_ends(panel, width):
    widget, _ = panel
    viewport, bar = _scroll_controls(widget)
    widget.set_overlay_active(width > NAVIGATION_RAIL_WIDTH)
    actions = sorted(_actions(widget), key=lambda action: _bounds(action).top())
    main_pages = {spec.page for spec in NAV_ITEMS if not spec.footer}
    main = [action for action in actions if action.property("modelData") in main_pages]
    first_icon = next(item for item in _descendants(main[0]) if item.inherits("QQuickImage"))
    icon_x = _center(first_icon).x()
    assert icon_x == NAVIGATION_RAIL_WIDTH / 2
    widget.resize(width, 210)
    wait_until(lambda: viewport.height() < viewport.property("contentHeight"), description="overflow")
    track = _bounds(bar)
    viewport_bounds = _bounds(viewport)
    assert _bounds(main[0]).right() <= track.left(), "scrollbar overlaps a navigation button"
    assert _center(first_icon).x() == icon_x
    footer_positions = [_bounds(action) for action in actions if action not in main]
    assert track.bottom() <= min(rect.top() for rect in footer_positions)

    def leave_list():
        widget.parentWidget().setFocus()
        mouse_move(widget.parentWidget(), QPoint(300, 100), sync_cursor=True)
        wait_until(lambda: not _thumb_shown(bar), description="idle scrollbar to hide")

    mouse_move(widget, _center(main[0]), sync_cursor=True)
    wait_until(lambda: _thumb_shown(bar), description="hover to reveal scrollbar")
    assert _center(first_icon).x() == icon_x
    requested = []
    widget.page_requested.connect(requested.append)
    thumb = bar.property("contentItem")
    for action, edge, endpoint in (
        (main[-1], track.bottom() - 1, "atYEnd"), (main[0], track.top() + 1, "atYBeginning"),
    ):
        mouse_drag(widget, _center(thumb), QPoint(round(track.center().x()), round(edge)))
        wait_until(lambda endpoint=endpoint: viewport.property(endpoint), description=endpoint)
        assert viewport_bounds.contains(_bounds(action))
        assert [_bounds(item) for item in actions if item not in main] == footer_positions
    assert requested == []
    leave_list()
    widget.focus_current()
    wait_until(lambda: _thumb_shown(bar), description="focused list to reveal scrollbar")
    widget.resize(width, 550)
    wait_until(lambda: not _thumb_shown(bar), description="scrollbar to hide once content fits")


def test_navigation_preserves_order_and_routes_clicks_in_both_widths(panel):
    widget, _ = panel
    actions = sorted(_actions(widget), key=lambda item: _center(item).y())
    destinations, profile = actions[:-1], actions[-1]
    requested = []
    profiles = []
    widget.page_requested.connect(requested.append)
    widget.profile_requested.connect(lambda: profiles.append(True))
    widget.set_current_page(NAV_ITEMS[-1].page)
    for expanded, width in ((False, NAVIGATION_RAIL_WIDTH), (True, NAVIGATION_PANEL_WIDTH)):
        widget.resize(width, widget.height())
        widget.set_overlay_active(expanded)
        wait_until(lambda: widget.root_item().width() == widget.width(), description="panel width")
        for spec, action in zip(NAV_ITEMS, destinations, strict=True):
            accessible = QAccessible.queryAccessibleInterface(action)
            assert accessible.text(QAccessible.Text.Name) == spec.label
            assert accessible.state().selected == (spec.page == NAV_ITEMS[-1].page)
            assert (spec.label in _visible_text(action)) == expanded
            mouse_click(widget, Qt.MouseButton.LeftButton, pos=_center(action))
        mouse_click(widget, Qt.MouseButton.LeftButton, pos=_center(profile))
    assert requested == [int(spec.page) for spec in NAV_ITEMS] * 2
    assert profiles == [True, True]
    assert initials("Meeting Hall") in _visible_text(profile)
    colors = widget.root_item().property("avatarColors")
    assert tuple(colors.toVariant() if hasattr(colors, "toVariant") else colors) == avatar_colors(
        "meeting-hall"
    )


def test_current_page_gets_keyboard_focus_and_scrolls_into_view_above_footer(panel):
    widget, _ = panel
    widget.resize(NAVIGATION_RAIL_WIDTH, 210)
    target = next(item for item in reversed(NAV_ITEMS) if not item.footer)
    footer = next(
        action for action in _actions(widget)
        if action.property("modelData") == NAV_ITEMS[-1].page
    )
    wait_until(lambda: _center(footer).y() < widget.height(), description="pinned footer")
    footer_position = _center(footer)
    requested = []
    widget.page_requested.connect(requested.append)
    widget.set_current_page(target.page)
    widget.focus_current()
    focused = widget.quick_window().activeFocusItem()
    assert focused.property("modelData") == target.page
    assert 0 < _center(focused).y() < footer_position.y()
    assert _center(footer) == footer_position
    key_click(widget, Qt.Key.Key_Return)
    assert requested == [target.page]
    widget.set_current_page(-1)
    widget.focus_current()
    key_click(widget, Qt.Key.Key_Space)
    assert requested[-1] == NAV_ITEMS[0].page


def test_tab_reaches_the_footer_and_profile_in_a_short_panel(panel, all_controls_tab_focus):
    widget, _ = panel
    widget.resize(NAVIGATION_PANEL_WIDTH, 210)
    widget.set_overlay_active(True)
    widget.set_current_page(NAV_ITEMS[0].page)
    widget.focus_current()
    profile_requests = []
    widget.profile_requested.connect(lambda: profile_requests.append(True))
    for spec in NAV_ITEMS[1:]:
        key_click(widget, Qt.Key.Key_Tab)
        action = widget.quick_window().activeFocusItem()
        assert action.property("modelData") == spec.page
        assert 0 < _center(action).y() < widget.height()
    key_click(widget, Qt.Key.Key_Tab)
    key_click(widget, Qt.Key.Key_Space)
    assert profile_requests == [True]


def test_destination_tooltips_only_show_while_collapsed(panel, request):
    widget, _ = panel
    request.addfinalizer(QToolTip.hideText)
    first, *_, settings, profile = sorted(_actions(widget), key=lambda item: _center(item).y())

    dispatch_mouse_move(widget, _center(first))
    wait_until(QToolTip.isVisible, description="collapsed tooltip to show")
    assert QToolTip.text() == QAccessible.queryAccessibleInterface(first).text(QAccessible.Text.Name)

    widget.set_overlay_active(True)
    wait_until(lambda: not QToolTip.isVisible(), description="collapsed tooltip to dismiss")
    expanded_size = QSize(NAVIGATION_PANEL_WIDTH, widget.height())
    widget.resize(expanded_size)
    wait_for_geometry(widget.focusProxy(), size=expanded_size)
    for action in (first, settings):
        dispatch_mouse_move(widget, _center(action))
        assert action.property("hovered")
        assert not action.property("tooltipText")
        assert not QToolTip.isVisible()

    widget.root_item().setProperty("profileName", "<b>Hall</b> & Studio")
    dispatch_mouse_move(widget, _center(profile))
    wait_until(QToolTip.isVisible, description="profile tooltip to show")
    assert SWITCH_PROFILE_SOURCE in QToolTip.text()
    rendered_tooltip = QTextDocument()
    rendered_tooltip.setHtml(QToolTip.text())
    assert rendered_tooltip.toPlainText() == QAccessible.queryAccessibleInterface(profile).text(
        QAccessible.Text.Name
    )
    dispatch_mouse_move(widget.parentWidget(), QPoint(300, 100))
    wait_until(lambda: not QToolTip.isVisible(), description="profile tooltip to close on exit")


def test_whats_this_does_not_open_a_destination_tooltip(panel, request):
    widget, _ = panel
    QToolTip.hideText()
    request.addfinalizer(QToolTip.hideText)
    first = sorted(_actions(widget), key=lambda item: _center(item).y())[0]
    receiver = widget.focusProxy()
    point = _center(first)
    QApplication.sendEvent(
        receiver, QHelpEvent(QEvent.Type.WhatsThis, point, receiver.mapToGlobal(point))
    )
    assert not QToolTip.text()


def test_retranslation_refreshes_accessibility_and_tooltip_without_losing_focus(panel, request):
    widget, translations = panel
    page = NAV_ITEMS[0]
    widget.set_current_page(page.page)
    widget.focus_current()
    focused = widget.quick_window().activeFocusItem()
    request.addfinalizer(QToolTip.hideText)
    mouse_move(widget, _center(focused), sync_cursor=True)
    wait_until(QToolTip.isVisible, description="tooltip to show before translation")
    translations.update({page.label: "Localized page", SWITCH_PROFILE_SOURCE: "Localized profile"})
    widget.retranslate()
    assert focused.hasActiveFocus()
    accessible = QAccessible.queryAccessibleInterface(focused)
    assert accessible.text(QAccessible.Text.Name) == translations[page.label]
    profile = _actions(widget)[-1]
    assert translations[SWITCH_PROFILE_SOURCE] in profile.property("tooltipText")
    wait_until(
        lambda: QToolTip.isVisible() and QToolTip.text() == translations[page.label],
        description="hovered tooltip to update after translation",
    )
    mouse_move(widget.parentWidget(), QPoint(300, 100), sync_cursor=True)
    wait_until(lambda: not QToolTip.isVisible(), description="destination tooltip to close on exit")


def test_theme_refreshes_panel_and_selected_destination(panel, request):
    widget, _ = panel
    initial = current_theme().id
    request.addfinalizer(lambda: activate_theme(initial))
    theme = activate_theme("light" if initial == "dark" else "dark")
    widget.set_current_page(NAV_ITEMS[0].page)
    widget.apply_theme()
    mouse_move(widget.parentWidget(), QPoint(300, 100), sync_cursor=True)
    wait_until(
        lambda: widget.grab().toImage().pixelColor(0, 0) == QColor(theme.palette.surface),
        description="sidebar to repaint with the active theme",
    )
    action = next(action for action in _actions(widget) if action.property("selected"))
    assert action.property("iconColor") == QColor(theme.palette.accent_text)
    y = _center(action).y()
    assert _pixel(widget, QPoint(1, y)) == QColor(theme.palette.accent)
    assert _pixel(widget, QPoint(6, y)) == QColor(theme.palette.surface)
    icon = next(item for item in _descendants(action) if item.inherits("QQuickImage"))
    image = widget.grab(_bounds(icon).toAlignedRect()).toImage()
    icon_colors = {
        image.pixelColor(x, y).name()
        for x in range(image.width()) for y in range(image.height())
    }
    assert theme.palette.accent_muted in icon_colors

    widget.resize(NAVIGATION_PANEL_WIDTH, widget.height())
    widget.set_overlay_active(True)
    actions = sorted(_actions(widget), key=lambda item: _bounds(item).top())
    selected_label, inactive_label = [
        next(item for item in candidate.property("contentItem").childItems()
             if item.inherits("QQuickText"))
        for candidate in actions[:2]
    ]
    assert selected_label.property("color") == inactive_label.property("color")
    assert selected_label.property("font").weight() == inactive_label.property("font").weight()
