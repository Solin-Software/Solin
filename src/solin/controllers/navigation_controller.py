from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any, Protocol, TYPE_CHECKING

from PySide6.QtCore import QObject, Qt, Signal, Slot
from PySide6.QtWidgets import QStackedWidget

from .lazy_page_controller import LazyPageController


if TYPE_CHECKING:
    from ..widgets.navigation_shell import NavigationShell
    from ..widgets.projection.bar import ProjectionBar
    from ..widgets.quick_access_toolbar import QuickAccessToolbar


class PageBackNavigation(Protocol):
    @property
    def back_available_changed(self) -> Any: ...

    def can_go_back(self) -> bool: ...

    def go_back(self) -> None: ...


class NavigationController(QObject):
    """Owns page switching and routes window navigation to the active page."""

    back_available_changed = Signal(bool)

    def __init__(
        self,
        stack: QStackedWidget,
        lazy_pages: LazyPageController,
        *,
        shell: NavigationShell,
        projection_bar: ProjectionBar,
        quick_toolbar: QuickAccessToolbar,
        prepare_page: Callable[[int], None] | None = None,
        back_pages: Sequence[PageBackNavigation] = (),
    ) -> None:
        super().__init__(stack)
        self._stack = stack
        self._lazy_pages = lazy_pages
        self._shell = shell
        self._projection_bar = projection_bar
        self._quick_toolbar = quick_toolbar
        self._prepare_page = prepare_page
        self._back_pages = tuple(back_pages)
        self._back_available = self.can_go_back()
        stack.currentChanged.connect(self.refresh_back_availability)
        projection_bar.expanded_changed.connect(self.refresh_back_availability)
        shell.expanded_changed.connect(self.refresh_back_availability)
        projection_bar.expanded_changed.connect(self._sync_overlay_surfaces)
        shell.expanded_changed.connect(self._sync_overlay_surfaces)
        for page in self._back_pages:
            page.back_available_changed.connect(self.refresh_back_availability)

    def _back_target(self) -> PageBackNavigation | None:
        if self._projection_bar.is_expanded():
            return None
        current = self._stack.currentWidget()
        return next((page for page in self._back_pages if page is current and page.can_go_back()), None)

    def can_go_back(self) -> bool:
        return self._shell.is_expanded() or self._back_target() is not None

    @Slot()
    def refresh_back_availability(self) -> None:
        available = self.can_go_back()
        if available != self._back_available:
            self._back_available = available
            self.back_available_changed.emit(available)

    @Slot()
    def go_back(self) -> None:
        if self._shell.is_expanded():
            self._shell.dismiss()
            return
        page = self._back_target()
        if page is not None:
            page.go_back()

    @Slot(int)
    def activate_page(self, index: int) -> None:
        self.switch_page(index)
        page = self._stack.currentWidget()
        if page is not None:
            page.setFocus(Qt.FocusReason.OtherFocusReason)

    def switch_page(self, index: int) -> None:
        self._shell.close_for_navigation()
        if self._prepare_page is not None:
            self._prepare_page(index)
        self._lazy_pages.ensure_page(index)
        self._stack.setCurrentIndex(index)
        if self._projection_bar.is_expanded():
            self._projection_bar.collapse_overlay()
        self.update_quick_toolbar_browser_style()

    @Slot()
    def _sync_overlay_surfaces(self) -> None:
        drawer = self._shell.is_expanded()
        player = self._projection_bar.is_expanded()
        covered = drawer or player
        self._lazy_pages.set_browser_native_views_occluded(covered, preview=drawer and not player)
        self._quick_toolbar.set_content_overlay_active(covered)

    def update_quick_toolbar_browser_style(self) -> None:
        quick_toolbar = self._quick_toolbar
        browser_active = self._stack.currentWidget() is self._lazy_pages.browser_widget
        quick_toolbar.set_browser_overlay_mode(browser_active)
        quick_toolbar.set_browser_rect_mode(browser_active)
        if browser_active:
            quick_toolbar.raise_()
            quick_toolbar.reposition()

    def stop_browser_tab_projection(self) -> None:
        self._lazy_pages.stop_browser_tab_projection()
