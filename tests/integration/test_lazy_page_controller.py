import shutil

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QLabel, QPushButton, QStackedWidget, QWidget

from solin.controllers.lazy_page_controller import (
    LazyPageContext,
    LazyPageController,
    LazyPageHandlers,
)
from solin.core.foundation.runtime_paths import ProfilePaths
from tests._paths import REPO_ROOT
from tests._qt import wait_until


class _WidgetStub:
    def __init__(self):
        self.deleted = False

    def deleteLater(self):
        self.deleted = True


class _StackStub:
    def __init__(self):
        self._widgets = [_WidgetStub() for _ in range(8)]
        self._current_widget = self._widgets[0]

    def widget(self, index):
        return self._widgets[index]

    def insertWidget(self, index, widget):
        self._widgets.insert(index, widget)

    def removeWidget(self, widget):
        self._widgets.remove(widget)

    def currentWidget(self):
        return self._current_widget

    def setCurrentWidget(self, widget):
        assert widget in self._widgets
        self._current_widget = widget

    def count(self):
        return len(self._widgets)

    def indexOf(self, widget):
        try:
            return self._widgets.index(widget)
        except ValueError:
            return -1


class _WindowStub:
    def __init__(self):
        self.stack = _StackStub()
        self.lang = object()
        self.notifications = object()
        self.media_info_queue_factory = lambda _parent: object()
        self.media_info_service_factory = lambda _parent: object()
        self.browser_download_service = object()
        self.browser_download_service_factory = lambda: self.browser_download_service
        self.browser_image_fetch_service = object()
        self.browser_image_fetch_service_factory = lambda: self.browser_image_fetch_service
        self.projection_aspect_ratio_provider = lambda: object()
        self.browser_settings = object()
        self.playback_protection = object()
        self.profile_media_store = object()
        self.jwpub_import_thread_factory = object()
        self.document_conversion_service = object()
        self.qr_generation_session_factory = object()
        self.wifi_receive_server_factory = lambda _parent: object()
        self.profile_paths = ProfilePaths.from_roots(
            data_dir="data",
            cache_dir="cache",
            profile_id="main",
        )


class _BrowserStub:
    def __init__(self):
        self.stopped = False
        self.cleaned = False

    def _stop_tab_projection_internal(self):
        self.stopped = True

    def cleanup_browser(self):
        self.cleaned = True


class _ThemeAwareWidgetStub:
    def __init__(self):
        self.theme_applied = False
        self.updated = False

    def apply_theme(self):
        self.theme_applied = True

    def update(self):
        self.updated = True


class _SignalStub:
    def __init__(self):
        self.connected = []

    def connect(self, callback):
        self.connected.append(callback)


class _BrowserSignalStub(_BrowserStub):
    def __init__(self):
        super().__init__()
        self.project_image_signal = _SignalStub()
        self.project_video_signal = _SignalStub()
        self.stop_projection_signal = _SignalStub()
        self.project_tab_pixmap_signal = _SignalStub()
        self.stop_tab_projection_signal = _SignalStub()
        self.media_destination_signal = _SignalStub()


def _controller(window, *, project_video=None):
    if project_video is None:
        project_video = lambda *_args: None
    return LazyPageController(
        LazyPageContext(
            parent=window,
            stack=window.stack,
            lang_manager=window.lang,
            notifications=window.notifications,
            profile_paths=window.profile_paths,
            browser_settings=window.browser_settings,
            profile_media_store=window.profile_media_store,
            jwpub_import_thread_factory=window.jwpub_import_thread_factory,
            document_conversion_service=window.document_conversion_service,
            qr_generation_session_factory=window.qr_generation_session_factory,
            wifi_receive_server_factory=window.wifi_receive_server_factory,
            browser_download_service_factory=(window.browser_download_service_factory),
            browser_image_fetch_service_factory=(window.browser_image_fetch_service_factory),
            projection_aspect_ratio_provider=window.projection_aspect_ratio_provider,
            media_info_service_factory=window.media_info_service_factory,
            playback_protection=window.playback_protection,
        ),
        LazyPageHandlers(
            project_image=lambda *_args: None,
            project_video=project_video,
            stop_projection=lambda: None,
            project_tab_frame=lambda *_args: None,
            browser_media_destination=lambda *_args: None,
            wifi_add_single=lambda *_args: None,
            wifi_add_all=lambda *_args: None,
            wifi_play=lambda *_args: None,
        ),
    )


def test_lazy_page_controller_owns_lazy_widget_state():
    window = _WindowStub()

    controller = _controller(window)

    assert controller.browser_widget is None
    assert controller.wifi_receive_page is None
    assert not hasattr(controller, "_window")


def test_lazy_page_controller_replaces_stack_placeholder_in_place():
    window = _WindowStub()
    controller = _controller(window)

    old_widget = window.stack.widget(LazyPageController.BROWSER_INDEX)
    replacement = _WidgetStub()
    controller._replace_stack_widget(LazyPageController.BROWSER_INDEX, replacement)

    assert window.stack.count() == 8
    assert window.stack.widget(LazyPageController.BROWSER_INDEX) is replacement
    assert old_widget.deleted is True


def test_lazy_page_controller_preserves_selected_page_when_replacing_placeholder():
    window = _WindowStub()
    controller = _controller(window)
    old_widget = window.stack.widget(LazyPageController.BROWSER_INDEX)
    window.stack.setCurrentWidget(old_widget)
    replacement = _WidgetStub()

    controller._replace_stack_widget(LazyPageController.BROWSER_INDEX, replacement)

    assert window.stack.currentWidget() is replacement


def test_lazy_page_controller_reveals_browser_when_selected_qt_placeholder_is_replaced():
    window = _WindowStub()
    window.stack = QStackedWidget()
    for _index in range(8):
        window.stack.addWidget(QWidget())
    controller = _controller(window)
    placeholder = window.stack.widget(LazyPageController.BROWSER_INDEX)
    window.stack.setCurrentWidget(placeholder)
    browser = QWidget()
    controller._browser_widget = browser

    controller._install_browser_widget()

    assert window.stack.currentWidget() is browser
    assert window.stack.indexOf(placeholder) == -1


def test_lazy_page_controller_delegates_browser_lifecycle():
    window = _WindowStub()
    controller = _controller(window)
    browser = _BrowserStub()
    controller._browser_widget = browser

    controller.stop_browser_tab_projection()
    controller.cleanup_browser()

    assert browser.stopped is True
    assert browser.cleaned is True


def test_lazy_page_controller_adapts_browser_video_signal_to_projection_contract():
    window = _WindowStub()
    calls = []
    controller = _controller(window, project_video=lambda *args: calls.append(args))
    browser = _BrowserSignalStub()
    controller._browser_widget = browser

    controller._connect_browser_signals()
    browser.project_video_signal.connected[0]("https://example.test/video.mp4", "Talk")

    assert calls == [
        (
            "https://example.test/video.mp4",
            "Talk",
            [
                {
                    "url": "https://example.test/video.mp4",
                    "title": "Talk",
                    "type": "video",
                }
            ],
            None,
        )
    ]


def test_lazy_page_controller_routes_known_stack_indices(monkeypatch):
    window = _WindowStub()
    controller = _controller(window)
    calls = []

    monkeypatch.setattr(
        controller,
        "ensure_browser_widget",
        lambda: calls.append("browser"),
    )
    monkeypatch.setattr(
        controller,
        "ensure_wifi_receive_page",
        lambda: calls.append("wifi"),
    )

    controller.ensure_page(LazyPageController.BROWSER_INDEX)
    controller.ensure_page(LazyPageController.WIFI_INDEX)
    controller.ensure_page(999)

    assert calls == ["browser", "wifi"]


def test_lazy_page_controller_applies_theme_to_materialized_pages_only(monkeypatch):
    window = _WindowStub()
    controller = _controller(window)
    browser = _ThemeAwareWidgetStub()
    wifi = _ThemeAwareWidgetStub()
    controller._browser_widget = browser
    controller._wifi_receive_page = wifi

    def fail_if_materialized():
        raise AssertionError("apply_theme should not materialize lazy pages")

    for name in (
        "ensure_browser_widget",
        "ensure_wifi_receive_page",
    ):
        monkeypatch.setattr(controller, name, fail_if_materialized)

    controller.apply_theme()

    assert browser.theme_applied is True
    assert browser.updated is True
    assert wifi.theme_applied is True
    assert wifi.updated is True


def test_lazy_page_controller_builds_owned_browser_with_deferred_native_tabs(monkeypatch):
    import solin.widgets.browser.widget as browser_module

    class _BrowserFactory:
        def __init__(
            self,
            lang_manager,
            *,
            profile_paths,
            zoom_settings,
            download_service,
            image_fetch_service,
            aspect_ratio_provider,
            playback_protection,
            defer_initial_tabs,
            parent=None,
        ):
            self.lang_manager = lang_manager
            self.profile_paths = profile_paths
            self.zoom_settings = zoom_settings
            self.download_service = download_service
            self.image_fetch_service = image_fetch_service
            self.aspect_ratio_provider = aspect_ratio_provider
            self.playback_protection = playback_protection
            self.defer_initial_tabs = defer_initial_tabs
            self.parent = parent
            self.initial_tabs_preparation = type(
                "Preparation",
                (),
                {"completed": _SignalStub(), "start": lambda self: None},
            )()

    window = _WindowStub()
    controller = _controller(window)
    monkeypatch.setattr(browser_module, "BrowserWidget", _BrowserFactory)
    monkeypatch.setattr(controller, "_connect_browser_signals", lambda: None)

    browser = controller.ensure_browser_widget()

    assert browser is controller.browser_widget
    assert browser.lang_manager is window.lang
    assert browser.profile_paths is window.profile_paths
    assert browser.zoom_settings is window.browser_settings
    assert browser.download_service is window.browser_download_service
    assert browser.image_fetch_service is window.browser_image_fetch_service
    assert browser.aspect_ratio_provider is window.projection_aspect_ratio_provider
    assert browser.playback_protection is window.playback_protection
    assert browser.defer_initial_tabs is True
    assert browser.parent is window


def test_lazy_page_controller_reconciles_toolbar_after_browser_install():
    window = _WindowStub()
    controller = _controller(window)
    browser = _WidgetStub()
    reconciled: list[bool] = []
    controller._browser_widget = browser
    controller.set_browser_installed_callback(lambda: reconciled.append(True))

    controller._install_browser_widget()

    assert window.stack.widget(LazyPageController.BROWSER_INDEX) is browser
    assert reconciled == [True]


@pytest.mark.parametrize("shutdown_during_load", [False, True])
def test_lazy_page_controller_composes_wifi_session_and_view_once(monkeypatch, shutdown_during_load):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from solin.controllers import wifi_receive_session
    from solin.ui.qml import wifi_receive

    class PendingLoad(QObject):
        completed = Signal()
        failed = Signal(str)

        def __init__(self, parent):
            super().__init__(parent)
            self.start = Mock()

    session = Mock()
    create_session = Mock(return_value=session)
    bridge = SimpleNamespace(add_requested=Mock(), add_all_requested=Mock(), play_requested=Mock())
    page = QWidget()
    page.bridge = bridge
    page.qml_load_handle = PendingLoad(page)
    page.rootObject = object
    page.cleanup = Mock()
    create_page = Mock(return_value=page)
    monkeypatch.setattr(wifi_receive_session, "WifiReceiveSession", create_session)
    monkeypatch.setattr(wifi_receive, "WifiReceivePage", create_page)

    window = _WindowStub()
    controller = _controller(window)
    replace_page = Mock()
    monkeypatch.setattr(controller, "_replace_stack_widget", replace_page)

    assert controller.ensure_wifi_receive_page() is None
    assert controller.ensure_wifi_receive_page() is None
    assert controller.wifi_receive_session is None
    page.qml_load_handle.start.assert_called_once_with()
    create_session.assert_called_once()
    assert create_session.call_args.kwargs["jwpub_import_thread_factory"] is (
        window.jwpub_import_thread_factory
    )
    assert create_session.call_args.kwargs["wifi_receive_server_factory"] is (
        window.wifi_receive_server_factory
    )
    assert create_page.call_args.args == (session,)
    assert create_page.call_args.kwargs["qr_generation_session_factory"] is (
        window.qr_generation_session_factory
    )
    assert create_page.call_args.kwargs["media_info_service_factory"] is (
        window.media_info_service_factory
    )
    replace_page.assert_not_called()
    if shutdown_during_load:
        controller.cleanup_wifi_receive()
        page.qml_load_handle.completed.emit()
        assert controller.ensure_wifi_receive_page() is None
        page.cleanup.assert_called_once_with()
        session.cleanup.assert_called_once_with()
        replace_page.assert_not_called()
        return

    page.qml_load_handle.completed.emit()
    assert controller.wifi_receive_page is page
    assert controller.wifi_receive_session is session
    replace_page.assert_called_once_with(controller.WIFI_INDEX, page)
    bridge.add_requested.connect.assert_called_once()
    bridge.add_all_requested.connect.assert_called_once()
    bridge.play_requested.connect.assert_called_once()
    controller.cleanup_wifi_receive()


def test_lazy_wifi_page_recovers_from_qml_load_failure(tmp_path, monkeypatch, caplog):
    from unittest.mock import Mock

    from solin.controllers import wifi_receive_session
    from solin.controllers.navigation_controller import NavigationController
    from solin.ui.qml import loader, wifi_receive

    source = REPO_ROOT / "src" / "solin" / "qml"
    broken_qml = shutil.copytree(source, tmp_path / "qml")
    (broken_qml / "Solin" / "WifiReceiveConnection.qml").unlink()
    normal_loader = loader.__file__
    broken_loader = str(tmp_path / "ui" / "qml" / "loader.py")

    class Window(QWidget, _WindowStub):
        def __init__(self):
            QWidget.__init__(self)
            _WindowStub.__init__(self)
            self.lang = Mock(current_code="en")
            self.qr_generation_session_factory = Mock()
            self.media_info_service_factory = Mock()
            self.stack = QStackedWidget(self)
            for _ in range(8):
                self.stack.addWidget(QWidget())

    window = Window()
    controller = _controller(window)
    navigation = NavigationController(
        window.stack,
        controller,
        nav_buttons=tuple,
        projection_bar=lambda: None,
        quick_toolbar=lambda: None,
    )
    sessions = [
        Mock(state="idle", url="", start_error_code="", inactivity_stopped=False)
        for _ in range(3)
    ]
    for session in sessions:
        session.received_entries.return_value = []
    create_session = Mock(side_effect=sessions)
    monkeypatch.setattr(wifi_receive_session, "WifiReceiveSession", create_session)
    pages = []
    page_type = wifi_receive.WifiReceivePage

    def create_page(session, **options):
        monkeypatch.setattr(loader, "__file__", broken_loader if len(pages) < 2 else normal_loader)
        page = page_type(session, **options)
        page.cleanup = Mock(wraps=page.cleanup)
        pages.append(page)
        return page

    monkeypatch.setattr(wifi_receive, "WifiReceivePage", create_page)
    try:
        navigation.switch_page(controller.WIFI_INDEX)
        wait_until(
            lambda: window.stack.currentWidget().findChild(QPushButton) is not None,
            description="Wi-Fi recovery page",
        )
        failure = window.stack.currentWidget()
        assert failure is not pages[0]
        assert failure.findChild(QLabel).text()
        assert controller.wifi_receive_page is None
        assert controller.wifi_receive_session is None
        assert "WifiReceiveConnection" in caplog.text
        pages[0].cleanup.assert_called_once_with()
        sessions[0].cleanup.assert_called_once_with()
        sessions[0].deleteLater.assert_called_once_with()

        navigation.switch_page(0)
        navigation.switch_page(controller.WIFI_INDEX)
        assert window.stack.currentWidget() is failure
        retry = failure.findChild(QPushButton)
        retry.click()
        wait_until(retry.isEnabled, description="retry restored after the second failed load")

        assert window.stack.currentWidget() is failure
        assert controller.wifi_receive_page is None
        assert controller.wifi_receive_session is None
        pages[1].cleanup.assert_called_once_with()
        sessions[1].cleanup.assert_called_once_with()
        sessions[1].deleteLater.assert_called_once_with()

        retry.click()
        navigation.switch_page(0)
        wait_until(
            lambda: controller.wifi_receive_page is pages[2],
            description="successful Wi-Fi retry",
        )

        assert window.stack.currentIndex() == 0
        navigation.switch_page(controller.WIFI_INDEX)
        assert window.stack.currentWidget() is pages[2]
        assert window.stack.count() == 8
        assert pages[2].rootObject() is not None
        assert controller.wifi_receive_page is pages[2]
        assert controller.wifi_receive_session is sessions[2]
        sessions[2].cleanup.assert_not_called()
        navigation.switch_page(0)
        navigation.switch_page(controller.WIFI_INDEX)
        assert create_session.call_count == 3
    finally:
        controller.cleanup_wifi_receive()
        window.deleteLater()
