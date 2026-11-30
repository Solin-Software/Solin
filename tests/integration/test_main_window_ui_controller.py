from PySide6.QtCore import Qt
from PySide6.QtWidgets import QStackedWidget, QWidget

from solin.controllers.main_window_nav import MainPage, NAV_ITEMS
from solin.controllers.main_window_ui_controller import MainWindowUiController


def test_every_page_is_reachable_once_in_navigation():
    assert sorted(item.page for item in NAV_ITEMS) == list(MainPage)
    assert [item.page for item in NAV_ITEMS if item.footer] == [MainPage.SETTINGS]


def test_ui_controller_primes_native_hosts_before_browser_materializes(request):
    central = QWidget()
    request.addfinalizer(central.deleteLater)
    right_col = QWidget(central)
    stack = QStackedWidget(right_col)
    MainWindowUiController._prime_native_cursor_hosts(central, right_col, stack)
    for host in (right_col, stack):
        assert host.testAttribute(Qt.WidgetAttribute.WA_NativeWindow)
        assert host.windowHandle() is not None
