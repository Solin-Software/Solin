from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any, Protocol

from PySide6.QtCore import QObject, Signal, Slot
from PySide6.QtWidgets import QStackedWidget

from .lazy_page_controller import LazyPageController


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
        nav_buttons: Callable[[], Sequence[Any]],
        projection_bar: Callable[[], Any | None],
        quick_toolbar: Callable[[], Any | None],
        prepare_page: Callable[[int], None] | None = None,
        back_pages: Sequence[PageBackNavigation] = (),
    ) -> None:
        super().__init__(stack)
        self._stack = stack
        self._lazy_pages = lazy_pages
        self._nav_buttons = nav_buttons
        self._projection_bar = projection_bar
        self._quick_toolbar = quick_toolbar
        self._prepare_page = prepare_page
        self._back_pages = tuple(back_pages)
        self._back_available = self.can_go_back()
        stack.currentChanged.connect(self.refresh_back_availability)
        for page in self._back_pages:
            page.back_available_changed.connect(self.refresh_back_availability)

    def _back_target(self) -> PageBackNavigation | None:
        projection_bar = self._projection_bar()
        if projection_bar is not None and projection_bar.is_expanded():
            return None
        current = self._stack.currentWidget()
        return next((page for page in self._back_pages if page is current and page.can_go_back()), None)

    def can_go_back(self) -> bool:
        return self._back_target() is not None

    @Slot()
    def refresh_back_availability(self) -> None:
        available = self.can_go_back()
        if available != self._back_available:
            self._back_available = available
            self.back_available_changed.emit(available)

    @Slot()
    def go_back(self) -> None:
        page = self._back_target()
        if page is not None:
            page.go_back()

    def switch_page(self, index: int) -> None:
        if self._prepare_page is not None:
            self._prepare_page(index)
        self._lazy_pages.ensure_page(index)
        self._stack.setCurrentIndex(index)
        for button_index, button in enumerate(self._nav_buttons()):
            button.set_active(button_index == index)
        projection_bar = self._projection_bar()
        if projection_bar is not None and projection_bar.is_expanded():
            projection_bar.collapse_overlay()
        self.update_quick_toolbar_browser_style()

    def update_quick_toolbar_browser_style(self) -> None:
        quick_toolbar = self._quick_toolbar()
        if quick_toolbar is None:
            return
        browser_active = self._stack.currentWidget() is self._lazy_pages.browser_widget
        quick_toolbar.set_browser_overlay_mode(browser_active)
        quick_toolbar.set_browser_rect_mode(browser_active)
        if browser_active:
            quick_toolbar.raise_()
            quick_toolbar.reposition()

    def stop_browser_tab_projection(self) -> None:
        self._lazy_pages.stop_browser_tab_projection()
