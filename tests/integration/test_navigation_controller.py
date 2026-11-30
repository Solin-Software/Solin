from unittest.mock import Mock

from PySide6.QtCore import QObject, Signal

from solin.controllers.navigation_controller import NavigationController


class _LazyPagesStub:
    def __init__(self, browser_widget):
        self.browser_widget = browser_widget
        self.ensured = []
        self.stopped_browser_tab_projection = False
        self.occluded = False

    def set_browser_native_views_occluded(self, covered, *, preview):
        self.occluded = covered
        self.preview = preview

    def ensure_page(self, index):
        self.ensured.append(index)

    def stop_browser_tab_projection(self):
        self.stopped_browser_tab_projection = True


class _StackStub(QObject):
    currentChanged = Signal(int)

    def __init__(self, widgets):
        super().__init__()
        self.widgets = widgets
        self.current_index = 0

    def setCurrentIndex(self, index):
        self.current_index = index
        self.currentChanged.emit(index)

    def currentWidget(self):
        return self.widgets[self.current_index]


class _ShellStub(QObject):
    expanded_changed = Signal(bool)

    def __init__(self):
        super().__init__()
        self.expanded = False

    def is_expanded(self):
        return self.expanded

    def expand(self):
        self.expanded = True
        self.expanded_changed.emit(True)

    def dismiss(self):
        if self.expanded:
            self.expanded = False
            self.expanded_changed.emit(False)

    close_for_navigation = dismiss


class _ProjectionBarStub(QObject):
    expanded_changed = Signal(bool)

    def __init__(self, expanded=True):
        super().__init__()
        self.expanded = expanded
        self.collapsed = False

    def is_expanded(self):
        return self.expanded

    def collapse_overlay(self):
        self.collapsed = True
        self.expanded = False
        self.expanded_changed.emit(False)

    def expand_overlay(self):
        self.expanded = True
        self.expanded_changed.emit(True)


class _QuickToolbarStub:
    def __init__(self):
        self.browser_rect_modes = []
        self.browser_overlay_modes = []
        self.covered = False
        self.raised = False
        self.repositioned = False

    def set_content_overlay_active(self, covered):
        self.covered = covered

    def set_browser_rect_mode(self, active):
        self.browser_rect_modes.append(active)

    def set_browser_overlay_mode(self, active):
        self.browser_overlay_modes.append(active)

    def raise_(self):
        self.raised = True

    def reposition(self):
        self.repositioned = True


def _fixture(*, back_page=None, projection_expanded=True):
    page = back_page
    if page is None:
        page = object()
    browser = Mock()
    stack = _StackStub([page, browser])
    lazy_pages = _LazyPagesStub(browser)
    shell = _ShellStub()
    projection_bar = _ProjectionBarStub(expanded=projection_expanded)
    toolbar = _QuickToolbarStub()
    controller = NavigationController(
        stack,
        lazy_pages,
        shell=shell,
        projection_bar=projection_bar,
        quick_toolbar=toolbar,
        back_pages=() if back_page is None else (back_page,),
    )
    return controller, stack, lazy_pages, shell, projection_bar, toolbar


def test_sidebar_activation_focuses_destination_and_restores_page_controls():
    controller, stack, lazy_pages, shell, projection_bar, toolbar = _fixture()

    shell.expand()
    controller.activate_page(1)

    assert lazy_pages.ensured == [1]
    assert stack.current_index == 1
    assert not shell.is_expanded()
    stack.currentWidget().setFocus.assert_called_once()
    assert projection_bar.collapsed is True
    assert toolbar.browser_overlay_modes == [True]
    assert toolbar.browser_rect_modes == [True]
    assert toolbar.raised is True
    assert toolbar.repositioned is True


def test_back_dismisses_sidebar_and_preserves_expanded_projection():
    page = _BackPage()
    controller, _, lazy, shell, projection, toolbar = _fixture(back_page=page, projection_expanded=False)
    page.enter_detail()
    projection.expand_overlay()
    shell.expand()

    assert controller.can_go_back()
    controller.go_back()
    assert not shell.is_expanded()
    assert projection.is_expanded()
    assert lazy.occluded and toolbar.covered
    assert not lazy.preview
    assert not controller.can_go_back()
    assert page.visits == 0
    projection.collapse_overlay()
    assert not lazy.occluded and not toolbar.covered
    assert controller.can_go_back()


def test_stop_browser_tab_projection_delegates_to_lazy_pages():
    controller, _stack, lazy_pages, *_rest = _fixture()

    controller.stop_browser_tab_projection()

    assert lazy_pages.stopped_browser_tab_projection is True
    assert not hasattr(controller, "_window")


class _BackPage(QObject):
    back_available_changed = Signal()

    def __init__(self):
        super().__init__()
        self.available = False
        self.visits = 0

    def enter_detail(self):
        self.available = True
        self.back_available_changed.emit()

    def can_go_back(self):
        return self.available

    def go_back(self):
        self.visits += 1
        self.available = False
        self.back_available_changed.emit()


def test_window_back_follows_only_the_active_page():
    page = _BackPage()
    controller, _stack, *_rest = _fixture(back_page=page, projection_expanded=False)
    changes = []
    controller.back_available_changed.connect(changes.append)
    page.enter_detail()
    controller.switch_page(1)
    page.enter_detail()
    controller.go_back()
    assert page.visits == 0

    controller.switch_page(0)
    assert controller.can_go_back()
    controller.go_back()
    controller.go_back()

    assert page.visits == 1
    assert changes == [True, False, True, False]


def test_window_back_waits_for_projection_overlay_to_close():
    page = _BackPage()
    controller, _, _, _, projection, _ = _fixture(back_page=page, projection_expanded=False)
    changes = []
    controller.back_available_changed.connect(changes.append)
    page.enter_detail()

    projection.expand_overlay()
    assert not controller.can_go_back()
    controller.go_back()
    assert page.visits == 0

    projection.collapse_overlay()
    assert controller.can_go_back()
    controller.go_back()
    assert page.visits == 1
    assert changes == [True, False, True, False]
