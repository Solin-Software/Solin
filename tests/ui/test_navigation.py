from PySide6.QtCore import QPoint, QPointF, QSize, Qt, QUrl
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QSignalSpy, QTest

from solin.features.playback.presenter import Playback
from tests.support.playback import simulate_playback, start_playback
from tests.support.qml import QQmlListReference, qml, require_type
from tests.support.signals import wait_until
from tests.support.window_case import ShellCase


class NavigationTests(ShellCase):
    def setUp(self) -> None:
        simulate_playback(self)
        super().setUp()

    def test_expanded_menu_toggle_covers_the_header_without_moving_the_page(self) -> None:
        toggle = self.icon("menu")
        destination = self.open_section("library")
        original = self.stack().mapToScene(QPointF())
        old_width = toggle.width()
        qml(toggle).click()
        self.assertTrue(
            wait_until(destination.widthChanged, lambda: destination.width() > old_width, timeout_ms=1000)
        )
        self.assertAlmostEqual(toggle.width(), destination.width(), delta=1)
        self.assertEqual(self.stack().mapToScene(QPointF()), original)
        self.click(toggle.mapToScene(QPointF(toggle.width() - 6, toggle.height() / 2)).toPoint())
        self.assertFalse(self.window.property("menuOpen"))
        self.assertIs(self.window.activeFocusItem(), toggle)

    def test_menu_blocks_page_hover_and_keeps_tab_inside(self) -> None:
        selected = self.open_section("library")
        tabs = next(i for i in self.visual_items(self.workspace) if i.objectName() == "libraryTabs")
        target = require_type(tabs.property("currentItem"), QQuickItem)
        # The offscreen platform disables hover effects by default.
        self.addCleanup(target.setProperty, "hoverEnabled", target.property("hoverEnabled"))
        target.setProperty("hoverEnabled", True)
        point = target.mapToScene(target.boundingRect().center()).toPoint()
        QTest.mouseMove(self.window, point)
        self.assertTrue(target.property("hovered"))

        toggle = self.icon("menu")
        toggle.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Return)
        try:
            QTest.mouseMove(self.window, point + QPoint(1, 0))
            self.assertFalse(target.property("hovered"))
            self.assertIs(self.key(Qt.Key.Key_Tab), selected)
            self.assertIs(self.key(Qt.Key.Key_Up), self.icon("apps"))
            self.assertIs(self.key(Qt.Key.Key_Up), self.icon("playlists"))
            self.assertTrue(selected.property("current"))
            self.assertIs(self.key(Qt.Key.Key_Tab), toggle)
            self.assertIs(self.key(Qt.Key.Key_Backtab, Qt.KeyboardModifier.ShiftModifier), selected)
        finally:
            self.click(point)

    def assert_shows_icon(self, button: QQuickItem, glyph: str) -> None:
        self.assertIn(
            f"{glyph}.svg",
            [
                url.fileName()
                for item in self.visual_items(button)
                if item.isVisible() and isinstance(url := item.property("source"), QUrl)
            ],
        )

    def test_group_toggles_without_navigation_and_tracks_the_visible_selection(self) -> None:
        child = self.open_section("compositions")
        stack = self.stack()
        group = self.icon("apps")
        self.assertFalse(child.isVisible())
        self.assertTrue(group.property("current"))
        qml(self.icon("menu")).click()
        self.assertTrue(child.isVisible())
        self.assert_shows_icon(child, child.property("activeGlyph"))
        self.assertFalse(group.property("current"))
        group.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Return)
        self.assertFalse(child.isVisible())
        self.assertTrue(group.property("current"))
        self.assertIs(self.stack(), stack)
        self.key(Qt.Key.Key_Right)
        self.assertIs(self.window.activeFocusItem(), self.icon("library"))
        self.assertIs(self.key(Qt.Key.Key_Left), group)
        self.assertIs(self.key(Qt.Key.Key_Down), self.icon("library"))
        self.key(Qt.Key.Key_Return)
        self.assertTrue(self.icon("library").property("current"))
        self.assertIs(self.window.activeFocusItem(), group)
        self.assertFalse(self.window.property("menuOpen"))

    def test_compact_group_dismisses_without_changing_section(self) -> None:
        group = self.icon("apps")
        stack = self.stack()
        group.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Right)
        self.assertTrue(self.window.property("popupBlocking"))
        self.assertFalse(self.window.property("menuOpen"))
        first = self.window.activeFocusItem()
        second = self.key(Qt.Key.Key_Tab)
        self.assertIsNot(first, second)
        self.assertIs(self.key(Qt.Key.Key_Backtab, Qt.KeyboardModifier.ShiftModifier), first)
        self.assertIs(self.key(Qt.Key.Key_Down), second)
        self.key(Qt.Key.Key_Escape)
        self.wait_for_group_close()
        self.assertIs(self.window.activeFocusItem(), group)
        self.assertIs(self.stack(), stack)
        self.click(group.mapToScene(group.boundingRect().center()).toPoint())
        self.assertTrue(self.window.property("popupBlocking"))
        other = self.icon("playlists")
        self.click(other.mapToScene(other.boundingRect().center()).toPoint())
        self.wait_for_group_close()
        self.assertIs(self.stack(), stack)

    def wait_for_group_close(self) -> None:
        self.assertTrue(
            wait_until(
                qml(self.window).popupBlockingChanged, lambda: not self.window.property("popupBlocking")
            )
        )

    def test_compact_group_click_opens_the_chosen_section(self) -> None:
        group = self.icon("apps")
        library = self.icon("library")
        self.click(group.mapToScene(group.boundingRect().center()).toPoint())
        self.assertTrue(self.window.property("popupBlocking"))
        choice = next(
            item
            for item in self.visual_items(self.window.contentItem())
            if item.isVisible()
            and item.activeFocusOnTab()
            and item.property("text") == library.property("text")
        )
        self.assert_shows_icon(choice, library.property("glyph"))
        self.click(choice.mapToScene(choice.boundingRect().center()).toPoint())
        self.wait_for_group_close()
        self.assertTrue(library.property("current"))
        self.assertTrue(group.property("current"))

    def test_short_sidebar_scrolls_destinations_without_moving_the_footer(self) -> None:
        group = self.icon("apps")
        settings = self.icon("settings")
        toggle = self.icon("menu")
        for height in (self.window.minimumHeight(), 492):
            self.window.setMinimumHeight(height)
            self.resize_window(self.window, QSize(800, height))
            self.open_section("meetings")
            footer = settings.mapToScene(QPointF())
            qml(toggle).click()
            group.forceActiveFocus(Qt.FocusReason.TabFocusReason)
            for glyph in ("library", "receive", "compositions"):
                last = self.key(Qt.Key.Key_Down)
                self.assertIs(last, self.icon(glyph))
            self.assertLessEqual(
                last.mapToScene(QPointF(0, last.height())).y(), footer.y() - settings.height()
            )
            first = self.key(Qt.Key.Key_Home)
            self.assertIs(first, self.icon("meetings"))
            self.assertGreaterEqual(
                first.mapToScene(QPointF()).y(), toggle.mapToScene(QPointF(0, toggle.height())).y()
            )
            self.assertEqual(settings.mapToScene(QPointF()), footer)
            self.key(Qt.Key.Key_Escape)

    def test_header_controls_stay_at_the_trailing_inset_with_or_without_a_badge(self) -> None:
        with self.controls(b"""
            PageHeader {
                title: "Room"
                horizontalInset: 12
                controls: Button { text: "Settings" }
            }
        """) as (header,):
            button = require_type(QQmlListReference(header, "controls").at(0), QQuickItem)
            for badge in ("", "Beta"):
                header.setProperty("titleBadge", badge)
                badge_positions = []
                for width in (560, 960):
                    with self.subTest(badge=badge, width=width):
                        header.setWidth(width)
                        for item in self.visual_items(header):
                            item.ensurePolished()
                        end = button.mapToItem(header, QPointF(button.width(), 0)).x()
                        self.assertAlmostEqual(end, width - header.property("horizontalInset"), delta=1)
                        if badge:
                            label = next(i for i in self.visual_items(header) if i.property("text") == badge)
                            self.assertTrue(label.isVisible())
                            badge_positions.append(label.mapToItem(header, QPointF()).x())
                if badge:
                    self.assertAlmostEqual(*badge_positions, delta=1)

    def test_secondary_header_commands_share_the_overflow_as_space_changes(self) -> None:
        with self.controls(b"""
            HeaderActions {
                availableSpace: 600
                actions: [Action { text: "Primary" }]
                secondaryActions: [Action { text: "Secondary" }]
            }
        """) as (bar,):
            more = next(i for i in self.visual_items(bar) if i.property("glyph") == "more")
            for space, expected in ((600, 1), (40, 2), (600, 1)):
                bar.setProperty("availableSpace", space)
                self.assertTrue(more.isVisible())
                self.assertEqual(QQmlListReference(bar, "overflow").count(), expected)
                self.assertLessEqual(bar.implicitWidth(), space)

    def test_header_overflow_preserves_focus_without_triggering_hidden_actions(self) -> None:
        with self.controls(b"""
            HeaderActions {
                id: bar
                property int count: 0
                availableSpace: 600
                actions: [
                    Action { text: "A" },
                    Action { text: "B"; onTriggered: bar.count++ }
                ]
            }
        """) as (bar,):
            (first,) = (
                item for item in self.visual_items(bar) if item.isVisible() and item.activeFocusOnTab()
            )
            first.forceActiveFocus(Qt.FocusReason.TabFocusReason)
            second = self.key(Qt.Key.Key_Right)
            self.assertIsNot(first, second)
            bar.setProperty("availableSpace", 0)
            self.assertFalse(second.isVisible())
            self.assertTrue(self.window.activeFocusItem().isVisible())
            self.key(Qt.Key.Key_Space)
            self.assertEqual(bar.property("count"), 0)
            self.key(Qt.Key.Key_Escape)
            bar.setProperty("availableSpace", 600)
            self.assertTrue(second.hasActiveFocus())
            self.key(Qt.Key.Key_Space)
            self.assertEqual(bar.property("count"), 1)

    def test_tab_is_clickable_along_the_indicator_line(self) -> None:
        with self.controls(b'PageTabs { width: 320; titles: ["A", "B"] }') as (tabs,):
            tabs.ensurePolished()
            tabs.property("contentItem").ensurePolished()
            second = require_type(QQmlListReference(tabs, "contentChildren").at(1), QQuickItem)
            x = second.mapToItem(tabs, second.boundingRect().center()).x()
            self.click(tabs.mapToScene(QPointF(x, tabs.height() - 1)).toPoint())
            self.assertEqual(tabs.property("currentIndex"), 1)

    def test_tabs_separate_focus_from_selection(self) -> None:
        with self.controls(b'PageTabs { width: 320; titles: ["A", "B"] }') as (tabs,):
            first = require_type(QQmlListReference(tabs, "contentChildren").at(0), QQuickItem)
            first.forceActiveFocus(Qt.FocusReason.TabFocusReason)
            second = self.key(Qt.Key.Key_Right)
            self.assertIsNot(first, second)
            self.assertTrue(first.property("checked"))
            self.assertFalse(second.property("checked"))
            self.key(Qt.Key.Key_Return)
            self.assertTrue(second.property("checked"))
            self.key(Qt.Key.Key_Left)
            self.key(Qt.Key.Key_Space)
            self.assertTrue(first.property("checked"))

    def test_player_reserves_space_across_sections_and_details_until_closed(self) -> None:
        self.open_section("playlists")
        stack = self.stack()
        full_height = stack.height()
        settings = self.icon("settings")
        settings_origin = settings.mapToScene(QPointF())
        player = require_type(self.engine.findChild(Playback), Playback)
        self.assertFalse(player.hasSession)
        start_playback(player, 2, 1)
        self.engine.incubationController().incubateFor(1000)
        epoch = player.epoch
        close = self.icon("close")
        self.assertLess(stack.height(), full_height)
        self.open_section("library")
        stack = self.stack()
        self.assertTrue(close.isVisible())
        bar = next(i for i in self.visual_items(self.window.contentItem()) if hasattr(i, "closeRequested"))
        self.assertEqual(bar.mapToItem(stack, QPointF()), QPointF(0, stack.height()))
        self.assertEqual(bar.width(), stack.width())
        self.assertEqual(settings.mapToScene(QPointF()), settings_origin)
        self.open_automations()
        stack = self.stack()
        self.assertTrue(close.isVisible())
        self.assertEqual(player.epoch, epoch)
        self.assertGreaterEqual(close.mapToItem(stack, QPointF()).y(), stack.height())
        close.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Return)
        self.assertFalse(player.hasSession)
        self.assertFalse(player.property("playing"))
        self.assertEqual(stack.height(), full_height)
        self.assertTrue(self.window.property("canGoBack"))

    def test_button_grid_is_one_tab_stop_with_spatial_navigation(self) -> None:
        with self.controls(b"""
            Button { text: "Before" }
            Grid {
                id: grid
                columns: 2
                ButtonNavigation {
                    id: movement
                    columns: grid.columns
                    buttons: grid.children.filter(item => item instanceof Button)
                }
                Repeater {
                    model: 4
                    Button {
                        checkable: true
                        focusPolicy: movement.tabStop === this ? Qt.TabFocus : Qt.NoFocus
                        Keys.onPressed: event => movement.handle(event)
                    }
                }
            }
        """) as (before, grid):
            grid.ensurePolished()
            before.forceActiveFocus(Qt.FocusReason.TabFocusReason)
            first = self.key(Qt.Key.Key_Tab)
            below = self.key(Qt.Key.Key_Down)
            self.assertGreater(below.y(), first.y())
            self.assertEqual(below.x(), first.x())
            adjacent = self.key(Qt.Key.Key_Right)
            self.assertGreater(adjacent.x(), below.x())
            self.assertEqual(adjacent.y(), below.y())
            self.key(Qt.Key.Key_Return)
            self.assertTrue(adjacent.property("checked"))
            self.assertIs(self.key(Qt.Key.Key_Backtab, Qt.KeyboardModifier.ShiftModifier), before)
            self.assertIs(self.key(Qt.Key.Key_Tab), adjacent)

    def test_back_dismisses_menu_before_history_and_rejects_reentry(self) -> None:
        self.open_section("library")
        menu = self.icon("menu")
        qml(menu).click()
        self.assertFalse(self.window.property("canGoBack"))
        self.back(Qt.FocusReason.ShortcutFocusReason)
        self.assertFalse(self.window.property("menuOpen"))
        stack = self.stack()
        root = stack.property("currentItem")
        page = self.open_two_levels(stack)
        qml(menu).click()
        self.back(Qt.FocusReason.MouseFocusReason)
        self.assertFalse(self.window.property("menuOpen"))
        self.assertIs(stack.property("currentItem"), page)
        self.back(Qt.FocusReason.ShortcutFocusReason)
        if stack.property("busy"):
            self.assertFalse(self.window.property("canGoBack"))
            self.back(Qt.FocusReason.MouseFocusReason)
        self.wait_for_stack(stack)
        first = stack.property("currentItem")
        self.assertEqual(stack.property("depth"), 2)
        self.open_section("playlists")
        self.assertFalse(self.window.property("canGoBack"))
        self.open_section("library")
        self.assertIs(self.stack().property("currentItem"), first)
        self.assertTrue(self.window.property("canGoBack"))
        group = self.icon("apps")
        group.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Return)
        self.assertTrue(self.window.property("popupBlocking"))
        self.key(Qt.Key.Key_Return)
        self.wait_for_group_close()
        self.assertIs(stack.property("currentItem"), root)
        self.assertFalse(self.window.property("canGoBack"))

    def test_modal_blocks_back_even_when_focus_leaves_the_editor(self) -> None:
        self.open_automations()
        stack = self.stack()
        page = stack.property("currentItem")
        with self.controls(b"""
            Item {
                function start() { editor.open() }
                function cancel() { editor.reject() }
                EditDialog {
                    id: editor
                    canSave: true
                    enter: null
                    exit: Transition { NumberAnimation { property: "opacity"; to: 0; duration: 60 } }
                }
            }
        """) as (host,):
            qml(host).start()
            try:
                self.assertFalse(self.window.property("canGoBack"))
                self.icon("menu").forceActiveFocus()
                self.assertFalse(self.window.property("canGoBack"))
                self.back(Qt.FocusReason.MouseFocusReason)
                self.assertIs(stack.property("currentItem"), page)
            finally:
                qml(host).cancel()
            self.assertFalse(self.window.property("canGoBack"))
            self.assertTrue(QSignalSpy(qml(self.window).canGoBackChanged).wait(1500))
        self.assertTrue(self.window.property("canGoBack"))

    def test_nested_popups_block_commands_without_focus_or_dimming(self) -> None:
        self.open_automations()
        stack = self.stack()
        page = stack.property("currentItem")
        with self.controls(b"""
            Item {
                property bool showing: picker.popup.visible
                function start() { picker.popup.open() }
                function openSecond() { clock.open() }
                function closeSecond() { clock.close() }
                LanguagePicker { id: picker; language: "en_US" }
                TimePickerPopup { id: clock; twelveHour: false; minuteStep: 1 }
            }
        """) as (picker,):
            qml(picker).start()
            qml(picker).openSecond()
            qml(picker).closeSecond()
            self.icon("menu").forceActiveFocus()
            self.assertTrue(picker.property("showing"))
            self.assertTrue(self.window.property("shortcutsBlocked"))
            self.back(Qt.FocusReason.MouseFocusReason)
            self.assertIs(stack.property("currentItem"), page)
        self.assertTrue(self.window.property("canGoBack"))
