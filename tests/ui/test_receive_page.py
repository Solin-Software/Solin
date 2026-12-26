"""The receive page in a real window, fed by uploads over loopback."""

from unittest.mock import patch

from PySide6.QtCore import QObject, QPointF, QSize, Qt
from PySide6.QtGui import QAccessible, QGuiApplication
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest

from solin.features.ingest.controller import Ingest
from solin.features.playlists.presenter import Playlists
from solin.features.profiles.session import ProfileSession
from solin.features.receive.page import TEXT
from solin.features.receive.presenter import Receive
from tests.support.local_publication import build_catalog_jwpub
from tests.support.playback import simulate_playback
from tests.support.qml import qml, require_type
from tests.support.receive import Device, network, png
from tests.support.signals import wait_until
from tests.support.window_case import ShellCase


class ReceivePageTests(ShellCase):
    def setUp(self):
        simulate_playback(self)
        self.enterContext(network("127.0.0.1"))
        super().setUp()
        self.attach()

    def attach(self):
        self.session = require_type(self.workspace.property("session"), ProfileSession)
        self.receive = require_type(self.session.receive, Receive)
        self.ingest = require_type(self.session.ingest, Ingest)
        self.resize_window(self.window, QSize(1200, 800))
        self.open_page()

    def open_page(self):
        self.open_section("receive")
        self.polish()

    def polish(self):
        self.app.processEvents()
        self.engine.incubationController().incubateFor(1000)
        for item in self.visual_items(self.window.contentItem()):
            item.ensurePolished()
        self.app.processEvents()

    def shown(self, name: str) -> list[QQuickItem]:
        return [
            item
            for item in self.visual_items(self.window.contentItem())
            if item.objectName() == name and item.isVisible()
        ]

    def item(self, name: str) -> QQuickItem:
        (value,) = self.shown(name)
        return value

    def start(self) -> Device:
        self.item("startReceiving").forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Return)
        self.assertTrue(wait_until(self.receive.changed, lambda: self.receive.state == "receiving"))
        self.polish()
        return Device(str(self.receive.address))

    def send(self, device: Device, name: str, data: bytes) -> None:
        count = len(self.receive._rows.items) + 1
        self.assertEqual(device.send(name, data), 201)
        self.assertTrue(wait_until(self.receive.itemsChanged, lambda: len(self.receive._rows.items) == count))
        self.polish()

    def cards(self) -> list[QQuickItem]:
        cards = [
            item
            for item in self.visual_items(self.item("receivedGrid"))
            if item.property("itemKey") and item.isVisible() and not item.property("pooled")
        ]
        return sorted(cards, key=lambda card: card.property("index"))

    def focus_card(self, row: int) -> QQuickItem:
        grid = self.item("receivedGrid")
        grid.setProperty("currentIndex", row)
        grid.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.polish()
        return self.cards()[row]

    def test_keyboard_focus_follows_start_and_stop(self):
        self.start()
        self.assertTrue(self.item("copyReceiveAddress").hasActiveFocus())
        self.assertTrue(self.item("receiveStatus").property("text"))
        header = qml(self.item("receivePage").property("header"))
        stop = next(
            item for item in self.visual_items(header) if item.isVisible() and item.inherits("QQuickButton")
        )
        stop.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Space)
        self.assertTrue(self.item("startReceiving").hasActiveFocus())
        self.assertTrue(wait_until(self.receive.changed, lambda: self.receive.state == "idle"))
        self.assertTrue(self.item("startReceiving").hasActiveFocus())

    def test_connection_moves_with_the_width_and_keeps_focus(self):
        device = self.start()
        self.send(device, "a.png", png())
        copy, grid = self.item("copyReceiveAddress"), self.item("receivedGrid")
        copy.forceActiveFocus(Qt.FocusReason.TabFocusReason)

        def position(item: QQuickItem) -> QPointF:
            return item.mapToScene(QPointF())

        self.assertGreaterEqual(position(copy).x(), position(grid).x() + grid.width())
        self.resize_window(self.window, QSize(640, 700))
        self.polish()
        self.assertLess(position(copy).y(), position(self.cards()[0]).y())
        self.assertTrue(copy.hasActiveFocus())
        # Keys pressed on the connection must not reach the cards below it.
        self.key(Qt.Key.Key_Delete)
        self.assertFalse(self.receive.removedTitle)
        self.resize_window(self.window, QSize(1200, 800))
        self.polish()
        self.assertGreaterEqual(position(copy).x(), position(grid).x() + grid.width())
        self.assertTrue(copy.hasActiveFocus())

    def test_enter_projects_and_delete_can_be_undone_from_the_keyboard(self):
        device = self.start()
        for index in range(3):
            self.send(device, f"{index}.png", png(0xFF000000 + index))
        # Window shortcuts only reach an active window.
        self.activate_window()
        self.focus_card(1)
        self.key(Qt.Key.Key_Return)
        player = self.session.player
        self.assertTrue(wait_until(player.trackChanged, lambda: player.service.current is not None))
        assert player.service.current
        self.assertEqual(player.service.current.title, "1")
        self.focus_card(1)
        self.key(Qt.Key.Key_Delete)
        self.polish()
        self.assertEqual([card.property("itemTitle") for card in self.cards()], ["0", "2"])
        self.assertTrue(self.shown("removedItem"))
        self.assertTrue(self.item("receivedGrid").hasActiveFocus() or self.cards()[1].hasActiveFocus())
        self.key(Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        self.polish()
        cards = self.cards()
        self.assertEqual([card.property("itemTitle") for card in cards], ["0", "1", "2"])
        self.assertTrue(cards[1].hasActiveFocus())
        self.assertFalse(self.shown("removedItem"))

    def test_focused_card_scrolls_into_view_below_the_connection(self):
        device = self.start()
        for index in range(3):
            self.send(device, f"{index}.png", png(0xFF000000 + index))
        self.resize_window(self.window, QSize(640, 700))
        self.activate_window()
        grid = self.item("receivedGrid")
        grid.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        for key in (Qt.Key.Key_Right, Qt.Key.Key_Right):
            self.key(key)

            def hidden() -> float:
                card = self.window.activeFocusItem()
                assert card
                return card.mapToItem(grid, QPointF(0, card.height())).y() - grid.height()

            self.assertTrue(
                wait_until(qml(grid).contentYChanged, lambda: hidden() <= 1, timeout_ms=1500), hidden()
            )
        copy = self.item("copyReceiveAddress")
        copy.forceActiveFocus(Qt.FocusReason.BacktabFocusReason)
        self.polish()
        top = copy.mapToItem(grid, QPointF()).y()
        self.assertTrue(0 <= top <= grid.height() - copy.height())

    def test_leaving_the_page_withdraws_undo(self):
        device = self.start()
        self.send(device, "a.png", png())
        self.focus_card(0)
        self.key(Qt.Key.Key_Delete)
        self.assertTrue(self.receive.removedTitle)
        self.open_section("meetings")
        self.assertFalse(self.receive.removedTitle)

    def test_context_menu_offers_every_command_by_keyboard_and_pointer(self):
        device = self.start()
        self.send(device, "a.png", png())
        data = build_catalog_jwpub(self.database.parent / "source.jwpub").read_bytes()
        self.send(device, "Workbook.jwpub", data)
        # Popups are not QObject children of the window, and PySide drops the menu along with its owner.
        owner = next(
            item
            for item in self.visual_items(self.item("receivePage"))
            if item.findChild(QObject, "receivedMenu")
        )
        menu = qml(require_type(owner.findChild(QObject, "receivedMenu"), QObject))

        def commands() -> int:
            entries = (i for i in self.visual_items(self.window.contentItem()) if i.isVisible())
            return sum(entry.inherits("QQuickMenuItem") for entry in entries)

        self.focus_card(0)
        self.key(Qt.Key.Key_F10, Qt.KeyboardModifier.ShiftModifier)
        self.assertTrue(menu.property("visible"))
        media = commands()
        self.key(Qt.Key.Key_Escape)
        self.assertTrue(wait_until(menu.closed, lambda: not menu.property("visible")))
        card = self.cards()[1]
        point = card.mapToScene(QPointF(card.width() / 2, card.height() / 2)).toPoint()
        QTest.mouseClick(self.window, Qt.MouseButton.RightButton, Qt.KeyboardModifier.NoModifier, point)
        self.assertTrue(menu.property("visible"))
        self.assertEqual(menu.property("key"), card.property("itemKey"))
        self.assertEqual(commands(), media - 1)
        self.assertFalse(self.ingest.busy)

    def test_added_state_appears_after_saving_without_moving_the_card(self):
        device = self.start()
        self.send(device, "a.png", png())
        self.send(device, "b.png", png(0xFF000000))
        playlists = require_type(self.session.playlists, Playlists)
        self.receive.add(self.receive._rows.items[0].key)
        self.ingest.send("", "New")
        self.assertFalse(self.cards()[0].property("added"))
        self.assertTrue(wait_until(self.receive.itemsChanged, lambda: self.receive._rows.items[0].added))
        self.assertTrue(playlists.items)
        self.open_page()
        first, second = self.cards()
        self.assertEqual((first.property("added"), second.property("added")), (True, False))
        self.assertNotEqual(
            QAccessible.queryAccessibleInterface(first).text(QAccessible.Text.Description),
            QAccessible.queryAccessibleInterface(second).text(QAccessible.Text.Description),
        )

    def test_language_changes_on_the_open_page_and_on_the_phone(self):
        device = self.start()
        address = self.receive.address
        before = self.item("receiveStatus").property("text")
        page = device.request("GET")[1]
        self.session.settings.setLanguage("pt_BR")
        qml(self.window).applyLanguage("pt_BR")
        self.assertTrue(wait_until(self.receive._language.timeout, None))
        self.assertNotEqual(self.item("receiveStatus").property("text"), before)
        self.assertNotEqual(device.request("GET")[1], page)
        self.assertEqual(self.receive.address, address)

    def test_phone_page_uses_the_language_saved_in_the_profile(self):
        self.window.show()
        english = self.start().request("GET")[1]
        self.receive.stop()
        self.assertTrue(wait_until(self.receive.changed, lambda: self.receive.state == "idle"))
        self.session.settings.setLanguage("pt_BR")
        # Closing saves the preference before the profile is opened again.
        self.close_window_without_confirmation()
        # The profile session exists before its interface language is applied.
        self.create_window(database=self.database)
        self.attach()
        portuguese = self.start().request("GET")[1]
        self.assertIn(b'lang="pt-BR"', portuguese)
        source = str(TEXT["title"]).encode()
        self.assertIn(source, english)
        self.assertNotIn(source, portuguese)

    def test_phone_page_follows_the_desktop_theme(self):
        if self.app.platformName() == "offscreen":
            self.skipTest("The offscreen platform has no color scheme")
        hints = QGuiApplication.styleHints()
        self.addCleanup(hints.unsetColorScheme)
        hints.setColorScheme(Qt.ColorScheme.Light)
        device = self.start()
        self.assertIn(b'data-theme="light"', device.request("GET")[1])
        hints.setColorScheme(Qt.ColorScheme.Dark)
        self.assertIn(b'data-theme="dark"', device.request("GET")[1])

    def test_arrival_marks_the_group_that_hides_the_section(self):
        device = self.start()
        self.open_section("meetings")

        def marked() -> list[QQuickItem]:
            return [
                item
                for item in self.visual_items(self.window.contentItem())
                if item.isVisible() and item.property("attention") and item.property("glyph")
            ]

        self.assertFalse(marked())
        self.send(device, "a.png", png())
        (group,) = marked()
        self.assertEqual(group.property("glyph"), "apps")
        interface = QAccessible.queryAccessibleInterface(group)
        self.assertEqual(interface.text(QAccessible.Text.Description), group.property("attention"))
        self.open_page()
        self.assertFalse(marked())

    def test_failed_start_explains_itself_and_can_be_retried(self):
        with patch("solin.features.receive.presenter._networks", lambda: ((), "")):
            self.item("startReceiving").forceActiveFocus(Qt.FocusReason.TabFocusReason)
            self.key(Qt.Key.Key_Return)
            self.assertTrue(wait_until(self.receive.changed, lambda: self.receive.state == "idle"))
        self.polish()
        self.assertTrue(self.item("receiveNotice").property("text"))
        self.assertTrue(self.item("startReceiving").hasActiveFocus())
        self.start()
        self.assertFalse(self.shown("receiveNotice"))
