from __future__ import annotations

from unittest.mock import Mock

import pytest
from PySide6.QtCore import (
    QCoreApplication,
    QMetaObject,
    QObject,
    QPoint,
    QPointF,
    QSize,
    Qt,
    QTranslator,
    Signal,
)
from PySide6.QtGui import QGuiApplication, QPixmap
from PySide6.QtQuick import QQuickItem
from PySide6.QtQuickWidgets import QQuickWidget
from PySide6.QtTest import QSignalSpy, QTest

from solin.controllers.wifi_receive_session import WifiReceiveSession
from solin.core.foundation.qr_codes import generate_qr_png
from solin.core.ingest import wifi_server
from solin.ui.qml.wifi_receive import WifiReceivePage
from tests._qt import mouse_click, show_and_activate, wait_for_input_exposure, wait_until

_URL = "http://192.0.2.7:8123/example"


class _Server(QObject):
    server_started = Signal(str, int, str)
    server_stopped = Signal()
    file_received = Signal(str, str)
    error_occurred = Signal(str)
    inactivity_stopped = Signal()

    def __init__(self, parent):
        super().__init__(parent)
        self.start_error: wifi_server.WifiReceiveStartError | None = None
        self.visibility: list[bool] = []
        self.labels: dict[str, str] = {}
        self.running = False
        self.stopping = False

    def start(self, labels, theme):
        self.labels = labels
        if self.start_error is not None:
            self.error_occurred.emit(self.start_error.value)
            return
        self.running = True
        self.server_started.emit("192.0.2.7", 8123, _URL)

    def stop(self, *, wait=False):
        if self.running:
            self.stopping = True
        if wait and self.stopping:
            self.finish_stop()

    def finish_stop(self):
        self.running = self.stopping = False
        self.server_stopped.emit()

    def set_window_visible(self, visible):
        self.visibility.append(visible)

    def update_upload_page(self, labels, _theme):
        self.labels = labels


class _Qr(QObject):
    ready = Signal(bytes)
    failed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.requested_url = ""

    def start(self, url):
        self.requested_url = url
        return True

    def cancel(self):
        self.requested_url = ""

    close = cancel


class _MediaInfo(QObject):
    info_ready = Signal(str, QPixmap, str)

    def __init__(self, parent):
        super().__init__(parent)
        self.requests = []
        self.clear_count = 0

    def request(self, path, kind, *, require_title=True):
        self.requests.append((path, kind))

    def clear(self):
        self.clear_count += 1
        self.requests.clear()


@pytest.fixture
def receiver(request, tmp_path):
    server_type = getattr(request, "param", _Server)
    server_factory = (
        _Server
        if server_type is _Server
        else lambda parent: server_type(embedded_dir=tmp_path, parent=parent)
    )
    qr_factory = Mock()
    qr_factory.create.side_effect = _Qr
    media_factory = Mock(side_effect=_MediaInfo)
    session = WifiReceiveSession(
        Mock(),
        notifications=Mock(),
        document_conversion_service=Mock(),
        profile_media_store=Mock(),
        jwpub_import_thread_factory=Mock(),
        wifi_receive_server_factory=server_factory,
    )
    page = WifiReceivePage(
        session,
        locale=lambda: "en",
        qr_generation_session_factory=qr_factory,
        media_info_service_factory=media_factory,
    )
    try:
        page.qml_load_handle.start()
        wait_until(lambda: page.rootObject() is not None, description="Wi-Fi QML page")
        yield page, session.findChild(server_type), page.findChild(_Qr), page.findChild(_MediaInfo)
    finally:
        session.cleanup()
        page.cleanup()
        page.close()
        page.deleteLater()
        session.deleteLater()


def _item(page, name):
    item = _visual_item(page.rootObject(), name)
    assert item is not None
    return item


def _visual_item(root: QQuickItem, name: str) -> QQuickItem | None:
    if root.objectName() == name:
        return root
    for child in root.childItems():
        if match := _visual_item(child, name):
            return match
    return None


def _click(item):
    assert item.isVisible() and item.isEnabled()
    assert QMetaObject.invokeMethod(item, "click")
    QCoreApplication.processEvents()


@pytest.mark.parametrize("language", ["de", "fr_FR", "ru", "tl"])
def test_receive_qml_header_keeps_the_translated_title_and_stop_action_readable(
    receiver,
    compiled_translation_catalogs,
    language,
):
    page, _server, _qr, _media = receiver
    translator = QTranslator()
    assert translator.load(str(compiled_translation_catalogs / f"solin_{language}.qm"))
    assert QCoreApplication.installTranslator(translator)
    try:
        show_and_activate(page, size=QSize(396, 552))
        _click(_item(page, "wifiStart"))
        page.grabFramebuffer()
        text = translator.translate("WifiReceiveSession", "Receive via Wi-Fi")
        title = next(
            item
            for item in page.rootObject().findChildren(QQuickItem)
            if item.property("text") == text
        )
        stop = _item(page, "wifiStop")
        stop_text = translator.translate("WifiReceiveSession", "Stop receiving")
        stop_label = next(
            item for item in stop.findChildren(QQuickItem)
            if item.property("text") == stop_text
        )
        for width in (396, 240, 620):
            page.resize(width, 552)
            page.grabFramebuffer()
            assert stop.isVisible() and stop.isEnabled()
            assert stop_label.isVisible() and not stop_label.property("truncated"), (
                width, stop_text, stop_label.width(), stop_label.implicitWidth(),
                stop_label.property("contentWidth"),
            )
            assert stop_label.property("contentWidth") <= stop_label.width() + 1
            assert stop_label.property("contentHeight") <= stop_label.height() + 1
            assert title.isVisible() and not title.property("truncated")
            title_edge = title.mapToScene(QPointF(title.width(), title.height()))
            stop_start = stop.mapToScene(QPointF())
            stop_edge = stop.mapToScene(QPointF(stop.width(), stop.height()))
            assert title_edge.x() <= stop_start.x() or title_edge.y() <= stop_start.y()
            connection_top = _item(page, "wifiConnection").mapToScene(QPointF()).y()
            assert max(title_edge.y(), stop_edge.y()) <= connection_top
            assert stop_edge.x() <= width
    finally:
        QCoreApplication.removeTranslator(translator)


@pytest.mark.parametrize("receiver", [wifi_server.WifiReceiveServer], indirect=True)
@pytest.mark.parametrize("failure", ["no_port", "bind"])
def test_receive_qml_retranslates_an_existing_start_failure(
    receiver,
    compiled_translation_catalogs,
    monkeypatch,
    failure,
):
    page, server, _qr, _media = receiver
    system_detail = "the host refused the bind"
    if failure == "no_port":
        monkeypatch.setattr(wifi_server, "_find_free_port", lambda *_: None)
        source = "No network port is available in the configured range."
    else:

        def fail_bind(*_args):
            raise OSError(system_detail)

        monkeypatch.setattr(wifi_server, "_find_free_port", lambda *_: 8123)
        monkeypatch.setattr(wifi_server, "HTTPServer", fail_bind)
        source = "Could not start the server."
    show_and_activate(page, size=QSize(396, 552))
    _click(_item(page, "wifiStart"))
    message = _item(page, "wifiIdleMessage")
    assert not server.is_running and source in message.property("text")

    translator = QTranslator()
    assert translator.load(str(compiled_translation_catalogs / "solin_pt_BR.qm"))
    assert QCoreApplication.installTranslator(translator)
    try:
        translated = translator.translate("WifiReceiveSession", source)
        assert translated and translated != source
        wait_until(
            lambda: translated in message.property("text"),
            description="the translated port error on the existing page",
        )
        assert source not in message.property("text")
        assert system_detail not in message.property("text")
        assert _item(page, "wifiStart").isEnabled()
    finally:
        QCoreApplication.removeTranslator(translator)


@pytest.mark.parametrize(("width", "compact"), [(240, True), (418, False), (1120, False)])
def test_receive_qml_aligns_connection_and_reflows_without_moving_the_qr_contents(
    receiver,
    width,
    compact,
):
    page, _server, qr, _media = receiver
    page.resize(width, 740)
    page.show()
    QCoreApplication.processEvents()
    assert page.status() == QQuickWidget.Status.Ready
    _click(_item(page, "wifiStart"))
    page.grabFramebuffer()

    qr_box = _item(page, "wifiQr")
    title = _item(page, "wifiConnectionTitle")
    note = _item(page, "wifiTimeoutNote")
    before = qr_box.size()
    qr.ready.emit(generate_qr_png(_URL))
    QCoreApplication.processEvents()
    assert qr_box.size() == before
    assert _item(page, "wifiQrImage").property("paintedWidth") > 0

    qr_pos = qr_box.mapToScene(QPointF())
    title_pos = title.mapToScene(QPointF())
    note_end = note.mapToScene(QPointF(0, note.height())).y()
    assert _item(page, "wifiConnection").property("compact") is compact
    assert title_pos.x() >= qr_pos.x() + qr_box.width()
    if compact:
        assert _item(page, "wifiUrl").mapToScene(QPointF()).y() >= qr_pos.y() + qr_box.height()
    else:
        assert title_pos.y() == pytest.approx(qr_pos.y(), abs=1)
        if width == 1120:
            assert note_end == pytest.approx(qr_pos.y() + qr_box.height(), abs=1)
    url = _item(page, "wifiUrl")
    copy = _item(page, "wifiCopy")
    copy_start = copy.mapToItem(url, QPointF())
    copy_end = copy.mapToItem(url, QPointF(copy.width(), copy.height()))
    assert url.contains(copy_start) and url.contains(copy_end)
    assert url.property("readOnly")
    assert url.property("selectByMouse")


def test_receive_qml_keeps_connection_controls_stationary_while_scrolling_media(receiver):
    page, server, _qr, _media = receiver
    page.resize(850, 600)
    page.show()
    QCoreApplication.processEvents()
    _click(_item(page, "wifiStart"))
    for index in range(30):
        server.file_received.emit(f"{index}.jpg", f"Picture {index}.jpg")
    QCoreApplication.processEvents()
    gallery = _item(page, "wifiGallery")
    qr = _item(page, "wifiQr")
    count = _item(page, "wifiMediaCount")
    initial_positions = [item.mapToScene(QPointF()) for item in (qr, count)]
    start = gallery.property("contentY")

    assert QMetaObject.invokeMethod(gallery, "positionViewAtEnd")
    assert gallery.property("contentY") > start
    assert [item.mapToScene(QPointF()) for item in (qr, count)] == initial_positions


def test_receive_qml_compact_layout_keeps_a_media_row_visible(receiver):
    page, server, _qr, _media = receiver
    show_and_activate(page, size=QSize(396, 552))
    _click(_item(page, "wifiStart"))
    server.file_received.emit("file.jpg", "Picture.jpg")
    gallery = _item(page, "wifiGallery")
    qr = _item(page, "wifiQr")
    title = _item(page, "wifiConnectionTitle")

    for width in (396, 466, 467):
        page.resize(width, 552)
        page.grabFramebuffer()
        assert gallery.height() >= gallery.property("previewHeight") + gallery.property(
            "footerHeight"
        )
        assert gallery.mapToScene(QPointF(gallery.width(), 0)).x() <= width
        qr_edge = qr.mapToScene(QPointF(qr.width(), 0))
        assert title.mapToScene(QPointF()).x() > qr_edge.x()


@pytest.mark.parametrize(("language", "width", "height"), [
    ("fr_FR", 240, 552), ("tl", 396, 552), ("tl", 396, 470),
])
def test_receive_qml_scrolls_connection_out_of_the_way_on_short_pages(
    receiver, compiled_translation_catalogs, language, width, height,
):
    page, server, _qr, _media = receiver
    translator = QTranslator()
    assert translator.load(str(compiled_translation_catalogs / f"solin_{language}.qm"))
    assert QCoreApplication.installTranslator(translator)
    try:
        show_and_activate(page, size=QSize(width, height))
        _click(_item(page, "wifiStart"))
        page.grabFramebuffer()
        gallery = _item(page, "wifiGallery")
        qr = _item(page, "wifiQr")
        stop = _item(page, "wifiStop")
        def connection_is_exposed():
            return qr.mapToScene(QPointF()).y() >= stop.mapToScene(QPointF()).y() + stop.height()

        wait_until(
            connection_is_exposed,
            description="the connection visible at the beginning of the scroll area",
        )
        qr_y = qr.mapToScene(QPointF()).y()
        stop_y = stop.mapToScene(QPointF()).y()
        shares_scroll = qr.mapToItem(gallery, QPointF()).y() >= 0
        if height == 470:
            assert shares_scroll
        server.file_received.emit("file.jpg", "Picture.jpg")
        wait_until(
            lambda: gallery.property("currentItem") is not None and connection_is_exposed(),
            description="the first media row without scrolling away from the connection",
        )
        assert gallery.height() >= gallery.property("previewHeight") + gallery.property(
            "footerHeight"
        )

        assert QMetaObject.invokeMethod(gallery, "positionViewAtEnd")
        page.grabFramebuffer()
        card = gallery.property("currentItem")
        assert isinstance(card, QQuickItem)
        top = card.mapToItem(gallery, QPointF()).y()
        assert 0 <= top and top + card.height() <= gallery.height() + 1
        if shares_scroll:
            assert qr.mapToScene(QPointF()).y() < qr_y
            link = _item(page, "wifiUrl")
            link.forceActiveFocus(Qt.FocusReason.BacktabFocusReason)
            top = link.mapToItem(gallery, QPointF()).y()
            assert 0 <= top and top + link.height() <= gallery.height()
        else:
            assert qr.mapToScene(QPointF()).y() == qr_y
        assert stop.mapToScene(QPointF()).y() == stop_y
    finally:
        QCoreApplication.removeTranslator(translator)


@pytest.mark.parametrize("click_away", [False, True])
def test_receive_qml_hands_keyboard_focus_between_start_and_stop(receiver, click_away):
    page, server, _qr, _media = receiver
    show_and_activate(page, size=QSize(850, 600))
    start = _item(page, "wifiStart")
    stop = _item(page, "wifiStop")
    start.forceActiveFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(page, Qt.Key.Key_Return)
    QCoreApplication.processEvents()
    assert server.running and stop.property("visualFocus")

    QTest.keyClick(page, Qt.Key.Key_Return)
    assert server.stopping
    if click_away:
        corner = page.rect().bottomRight() - QPoint(4, 4)
        mouse_click(page, Qt.MouseButton.LeftButton, pos=corner)
    server.finish_stop()
    QCoreApplication.processEvents()
    assert start.property("visualFocus") is (not click_away)


def test_receive_qml_enter_activates_the_focused_action(receiver):
    page, server, _qr, _media = receiver
    show_and_activate(page, size=QSize(850, 600))
    _click(_item(page, "wifiStart"))
    server.file_received.emit("file.mp4", "Video.mp4")
    wait_until(
        lambda: _visual_item(page.rootObject(), "wifiAddMedia") is not None,
        description="the media actions",
    )
    play = QSignalSpy(page.bridge.play_requested)
    add = QSignalSpy(page.bridge.add_requested)
    _item(page, "wifiGallery").forceActiveFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(page, Qt.Key.Key_Return)
    assert play.count() == 1

    _item(page, "wifiAddMedia").forceActiveFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(page, Qt.Key.Key_Return)
    assert add.count() == 1
    assert play.count() == 1

    _item(page, "wifiRemoveMedia").forceActiveFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(page, Qt.Key.Key_Enter)
    dialog = page.rootObject().findChild(QObject, "wifiRemoveMediaDialog")
    assert dialog.property("opened")
    assert play.count() == 1


def test_receive_qml_scrolls_a_card_into_view_when_tabbing_to_its_actions(
    receiver,
    all_controls_tab_focus,
):
    page, server, _qr, _media = receiver
    show_and_activate(page, size=QSize(850, 600))
    _click(_item(page, "wifiStart"))
    for index in range(12):
        server.file_received.emit(f"{index}.jpg", f"Picture {index}.jpg")
    gallery = _item(page, "wifiGallery")
    wait_until(
        lambda: _visual_item(page.rootObject(), "wifiAddMedia") is not None,
        description="the first gallery row",
    )
    gallery.forceActiveFocus(Qt.FocusReason.TabFocusReason)
    for _ in range(36):
        QTest.keyClick(page, Qt.Key.Key_Tab)
        QCoreApplication.processEvents()
        focused = page.quickWindow().activeFocusItem()
        if focused is None or focused.objectName() not in {"wifiAddMedia", "wifiRemoveMedia"}:
            continue
        top = focused.mapToItem(gallery, QPointF()).y()
        assert 0 <= top and top + focused.height() <= gallery.height()
        if gallery.property("contentY") > 0:
            break
    assert gallery.property("contentY") > 0


def test_receive_qml_pointer_on_blank_gallery_clears_keyboard_focus(receiver):
    page, server, _qr, _media = receiver
    show_and_activate(page, size=QSize(850, 600))
    _click(_item(page, "wifiStart"))
    server.file_received.emit("file.jpg", "Picture.jpg")
    gallery = _item(page, "wifiGallery")
    wait_until(
        lambda: gallery.height() > gallery.property("cellHeight"),
        description="an exposed blank area below the first gallery row",
    )
    blank = gallery.mapToScene(QPointF(gallery.width() / 2, gallery.height() - 12)).toPoint()
    assert page.rect().contains(blank)

    stop = _item(page, "wifiStop")
    stop.forceActiveFocus(Qt.FocusReason.TabFocusReason)
    assert stop.property("visualFocus")
    mouse_click(page, Qt.MouseButton.LeftButton, pos=blank)
    assert not stop.property("visualFocus")

    gallery.forceActiveFocus(Qt.FocusReason.TabFocusReason)
    assert gallery.hasActiveFocus()
    mouse_click(page, Qt.MouseButton.LeftButton, pos=blank)
    assert not gallery.hasActiveFocus()

    url = _item(page, "wifiUrl")
    mouse_click(
        page, Qt.MouseButton.LeftButton, pos=url.mapToScene(QPointF(16, url.height() / 2)).toPoint()
    )
    assert url.hasActiveFocus()
    mouse_click(page, Qt.MouseButton.LeftButton, pos=blank)
    assert not url.hasActiveFocus()


@pytest.mark.parametrize("stop_before_cleanup", [False, True])
def test_receive_qml_releases_metadata_once_per_finished_session(receiver, stop_before_cleanup):
    page, server, qr, media = receiver
    session = server.parent()
    page.bridge.start()
    server.file_received.emit("file.jpg", "Picture.jpg")
    reset = QSignalSpy(session.media_reset)
    if stop_before_cleanup:
        page.bridge.stop()
        server.finish_stop()

    session.cleanup()
    page.cleanup()
    assert reset.count() == 1
    assert media.clear_count == 1
    assert not media.requests and not qr.requested_url
    assert page.bridge.media.rowCount() == 0


def test_receive_qml_confirms_before_removing_only_the_selected_card(receiver):
    page, server, _qr, _media = receiver
    show_and_activate(page, size=QSize(850, 600))
    _click(_item(page, "wifiStart"))
    server.file_received.emit("shared.jpg", "First.jpg")
    server.file_received.emit("shared.jpg", "Second.jpg")
    gallery = _item(page, "wifiGallery")
    wait_until(
        lambda: gallery.property("currentItem") is not None,
        description="the current received-media card",
    )
    dialog = page.rootObject().findChild(QObject, "wifiRemoveMediaDialog")
    assert dialog is not None

    def open_remove_confirmation():
        wait_for_input_exposure(page)
        first_card = gallery.property("currentItem")
        assert first_card is not None and first_card.property("mediaTitle") == "First.jpg"
        remove = _visual_item(first_card, "wifiRemoveMedia")
        assert remove is not None
        center = remove.mapToScene(QPointF(remove.width() / 2, remove.height() / 2)).toPoint()
        mouse_click(page, Qt.MouseButton.LeftButton, pos=center)
        assert dialog.property("opened")

    open_remove_confirmation()
    assert gallery.property("count") == 2

    page.hide()
    assert not dialog.property("opened")
    assert gallery.property("count") == 2
    show_and_activate(page)

    open_remove_confirmation()
    cancel = dialog.findChild(QQuickItem, "confirmationCancel")
    assert cancel is not None and cancel.hasActiveFocus()
    QTest.keyClick(page, Qt.Key.Key_Return)
    assert not dialog.property("opened")
    assert gallery.property("count") == 2

    open_remove_confirmation()
    wait_for_input_exposure(page)
    confirm = dialog.findChild(QQuickItem, "wifiRemoveMediaConfirm")
    assert confirm is not None
    confirm_center = confirm.mapToScene(
        QPointF(confirm.width() / 2, confirm.height() / 2)
    ).toPoint()
    mouse_click(page, Qt.MouseButton.LeftButton, pos=confirm_center)
    assert not dialog.property("opened")
    assert gallery.property("count") == 1

    add_all = QSignalSpy(page.bridge.add_all_requested)
    _click(_item(page, "wifiAddAll"))
    assert add_all.count() == 1
    (remaining,) = add_all.at(0)[0]
    assert remaining["orig_name"] == "Second.jpg"
    assert remaining["path"] == "shared.jpg"


def test_receive_qml_routes_actions_and_keeps_serving_when_the_page_is_hidden(receiver):
    page, server, qr, media = receiver
    page.resize(1120, 640)
    page.show()
    QCoreApplication.processEvents()
    start = _item(page, "wifiStart")
    idle_message = _item(page, "wifiIdleMessage").property("text")
    server.start_error = wifi_server.WifiReceiveStartError.BIND_FAILED
    _click(start)
    assert start.isEnabled()
    assert _item(page, "wifiIdleMessage").property("text") != idle_message

    server.start_error = None
    _click(start)
    assert qr.requested_url == _URL
    assert server.labels["lang"] == "en"
    assert _item(page, "wifiEmpty").isVisible()
    assert not _item(page, "wifiAddAll").isVisible()

    clipboard = QGuiApplication.clipboard()
    original = clipboard.text()
    try:
        copy = _item(page, "wifiCopy")
        center = copy.mapToScene(QPointF(copy.width() / 2, copy.height() / 2)).toPoint()
        QTest.mouseClick(page, Qt.MouseButton.LeftButton, pos=center)
        assert clipboard.text() == _URL
    finally:
        clipboard.setText(original)

    page.hide()
    assert server.visibility[-1] is False
    assert server.running
    server.file_received.emit("file.mp4", "Opening.mp4")
    server.file_received.emit("file.jpg", "Picture.jpg")
    page.show()
    QCoreApplication.processEvents()
    assert server.visibility[-1] is True
    assert media.requests == [("file.mp4", "video"), ("file.jpg", "image")]
    assert _item(page, "wifiGallery").property("count") == 2
    assert _item(page, "wifiMediaCount").property("text").endswith("2")
    assert not _item(page, "wifiEmpty").isVisible()

    add_all = QSignalSpy(page.bridge.add_all_requested)
    _click(_item(page, "wifiAddAll"))
    assert add_all.count() == 1
    assert [entry["path"] for entry in add_all.at(0)[0]] == ["file.mp4", "file.jpg"]
    assert _item(page, "wifiGallery").property("count") == 2

    # Qt Quick may create visible grid delegates after the next layout polish.
    wait_until(
        lambda: _visual_item(page.rootObject(), "wifiAddMedia") is not None,
        description="a received-media delegate",
    )
    add_one = QSignalSpy(page.bridge.add_requested)
    _click(_item(page, "wifiAddMedia"))
    assert add_one.count() == 1
    assert add_one.at(0)[0]["path"] in {"file.mp4", "file.jpg"}

    play = QSignalSpy(page.bridge.play_requested)
    page.bridge.playMedia(add_all.at(0)[0][0]["media_id"])
    assert play.count() == 1
    assert play.at(0)[0]["path"] == "file.mp4"

    _click(_item(page, "wifiStop"))
    assert server.stopping
    assert not _item(page, "wifiCopy").isEnabled()
    assert not start.isVisible()
    server.finish_stop()
    QCoreApplication.processEvents()
    assert start.isVisible()
    assert not page.bridge.media.rowCount()
    assert not qr.requested_url
