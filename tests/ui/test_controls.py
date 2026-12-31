from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QAccessible, QColor
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QSignalSpy, QTest

from solin.core.script_fonts import localized_font
from tests.support.qml import qml, require_type
from tests.support.signals import wait_until
from tests.support.window_case import ShellCase


def luminance(color: QColor) -> float:
    # WCAG relative luminance for opaque sRGB colors.
    def linear(channel: float) -> float:
        return channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4

    return 0.2126 * linear(color.redF()) + 0.7152 * linear(color.greenF()) + 0.0722 * linear(color.blueF())


class ControlsTests(ShellCase):
    def test_live_menu_changes_preserve_the_keyboard_target_until_it_disappears(self) -> None:
        self.activate_window()
        with self.controls(b"""
            Item {
                id: host
                property bool extra: false
                readonly property QtObject menu: options
                AppMenu {
                    id: options
                    MenuItem { text: "First" }
                    AppMenu.OptionalItem {
                        objectName: "extra"
                        text: "Extra"
                        implicitWidth: 480
                        included: host.extra
                    }
                    MenuItem { text: "Last" }
                }
            }
        """) as (host,):
            menu = qml(host.property("menu"))
            menu.open()
            self.assertTrue(wait_until(menu.opened, lambda: menu.property("opened")))
            width = menu.property("width")
            first = self.key(Qt.Key.Key_Down)
            last = self.key(Qt.Key.Key_Down)
            self.assertIsNot(first, last)
            host.setProperty("extra", True)
            self.assertGreater(menu.property("width"), width)
            self.assertIs(self.window.activeFocusItem(), last)
            extra = self.key(Qt.Key.Key_Up)
            self.assertEqual(extra.objectName(), "extra")
            triggered = [QSignalSpy(qml(item).triggered) for item in (first, extra, last)]
            host.setProperty("extra", False)
            self.assertEqual(menu.property("width"), width)
            self.key(Qt.Key.Key_Return)
            self.assertEqual([spy.count() for spy in triggered], [0, 0, 0])
            self.key(Qt.Key.Key_Escape)

    def test_grouped_picker_distinguishes_same_name_and_skips_headings(self) -> None:
        with self.controls(b"""
            SearchableComboBox {
                grouped: true
                searchCodes: false
                model: [
                    {code: "private-a", group: "East", shortLabel: "Room", label: "East / Room"},
                    {code: "private-b", group: "West", shortLabel: "Room", label: "West / Room"}
                ]
                currentValue: "private-a"
                onChosen: code => currentValue = code
            }
        """) as (picker,):
            picker.forceActiveFocus(Qt.FocusReason.TabFocusReason)
            original = picker.property("displayText")
            self.key(Qt.Key.Key_Down)
            self.key(Qt.Key.Key_Down)
            self.key(Qt.Key.Key_Return)
            self.assertEqual(picker.property("currentValue"), "private-b")
            self.assertNotEqual(original, picker.property("displayText"))
            for letter in "PRIVATE":
                self.key(Qt.Key(ord(letter)))
            self.key(Qt.Key.Key_Up)
            self.key(Qt.Key.Key_Return)
            self.assertEqual(picker.property("currentValue"), "private-b")
            self.key(Qt.Key.Key_Escape)
            self.key(Qt.Key.Key_E)
            self.key(Qt.Key.Key_A)
            self.key(Qt.Key.Key_Return)
            self.assertEqual(picker.property("displayText"), original)

    def test_only_grouped_lists_pin_a_heading_over_their_rows(self) -> None:
        def names(root: QQuickItem, role: QAccessible.Role) -> set[str]:
            items = (item for item in self.visual_items(root) if item.isVisible())
            faces = filter(None, map(QAccessible.queryAccessibleInterface, items))
            return {face.text(QAccessible.Text.Name) for face in faces if face.role() == role}

        self.activate_window()
        for grouped, expected in ((b"false", set()), (b"true", {"Second"})):
            picker = b"""
                SearchableComboBox {
                    readonly property Item options: popup.contentItem
                    grouped: %s
                    model: Array.from({length: 40}, (_, row) => ({
                        code: String(row), label: "Row " + row, group: row < 20 ? "First" : "Second"
                    }))
                    currentValue: "30"
                }
            """
            with self.subTest(grouped=grouped), self.controls(picker % grouped) as (combo,):
                combo.forceActiveFocus(Qt.FocusReason.TabFocusReason)
                self.key(Qt.Key.Key_Down)
                options = require_type(combo.property("options"), QQuickItem)
                frame = self.window.frameSwapped
                self.assertTrue(
                    wait_until(
                        frame, lambda options=options: "Row 30" in names(options, QAccessible.Role.ListItem)
                    )
                )
                self.assertEqual(names(options, QAccessible.Role.Heading), expected)
                self.key(Qt.Key.Key_Escape)

    def test_twelve_hour_reading_follows_the_locale_period_order(self) -> None:
        with self.controls(b"""
            Row {
                property var readings: [first.displayText, last.displayText]
                property var periods: [first.locale.pmText, last.locale.pmText]
                TimePicker { id: first; value: "19:30"; locale: Qt.locale("ko_KR") }
                TimePicker { id: last; value: "19:30"; locale: Qt.locale("en_US") }
            }
        """) as (row,):
            first, last = row.property("readings").toVariant()
            before, after = row.property("periods").toVariant()
            self.assertEqual(first, f"{before} 7:30")
            self.assertEqual(last, f"7:30 {after}")

    def test_script_typefaces_follow_the_interface_language(self) -> None:
        with self.controls(b"""
            Item {
                property var label: inherited.font
                Label { id: inherited; font: Typography.title }
            }
        """) as (item,):
            qml(self.window).applyLanguage("en_US")
            plain = item.property("label")
            for code in ("zh_CN", "ja_JP", "ko_KR", "en_US"):
                qml(self.window).applyLanguage(code)
                # Controls inherit the window font. Painted documents use the application font.
                for font in (item.property("label"), self.app.font()):
                    self.assertEqual(font.families(), localized_font(font, code).families())
                    self.assertEqual(font.styleHint(), localized_font(font, code).styleHint())
                self.assertEqual(item.property("label").pixelSize(), plain.pixelSize())
            self.assertEqual(item.property("label").families(), plain.families())

    def test_default_dialog_measures_wrapped_content_and_buttons(self) -> None:
        warnings: list[str] = []
        self.engine.warnings.connect(lambda errors: warnings.extend(e.toString() for e in errors))
        self.window.show()
        self.assertTrue(QTest.qWaitForWindowExposed(self.window))
        with self.controls(b"""
            Item {
                readonly property real bodyHeight: message.height
                readonly property real textHeight: message.implicitHeight
                AppDialog {
                    footer: DialogFooter { text: "Done" }
                    contentItem: DialogMessage { id: message; text: "A long message ".repeat(20) }
                    Component.onCompleted: open()
                }
            }
        """) as (host,):
            self.assertTrue(wait_until(self.window.afterAnimating, lambda: host.property("bodyHeight") > 0))
            self.assertGreater(host.property("textHeight"), 0)
            self.assertGreaterEqual(host.property("bodyHeight"), host.property("textHeight"))
            self.assertFalse([warning for warning in warnings if "Binding loop" in warning])

    def test_dialog_follows_window_palette_across_closed_theme_changes(self) -> None:
        # Drive the window role directly so this also exercises the offscreen backend.
        with self.controls(b"""
            Item {
                readonly property color bodySurface: dialog.palette.window
                readonly property color footerSurface: dialog.footer.palette.window
                function setSurface(color: color) { ApplicationWindow.window.palette.window = color }
                function showDialog(show: bool) { dialog.visible = show }
                EditDialog {
                    id: dialog
                    canSave: true
                    enter: null
                    exit: null
                }
            }
        """) as (host,):
            for surface in (QColor("white"), QColor("black"), QColor("white")):
                qml(host).setSurface(surface)
                qml(host).showDialog(True)
                self.assertEqual(host.property("bodySurface"), surface)
                self.assertEqual(host.property("footerSurface"), surface)
                qml(host).showDialog(False)

    def test_modal_body_masks_contrasting_content_behind_it(self) -> None:
        with self.controls(b"""
            Rectangle {
                width: window.width
                height: window.height
                readonly property var window: Window.window
                color: "black"
                Rectangle {
                    x: parent.mapFromItem(null, parent.width / 2, 0).x
                    width: parent.width / 2
                    height: parent.height
                    color: "white"
                }
                AppDialog {
                    width: 300; height: 200
                    enter: null; exit: null
                    Component.onCompleted: open()
                }
            }
        """):
            self.window.show()
            self.assertTrue(QTest.qWaitForWindowExposed(self.window))
            frame = self.window.grabWindow()
            middle = frame.rect().center()
            offset = QPoint(round(48 * frame.devicePixelRatio()), 0)
            outside = middle + QPoint(0, round(140 * frame.devicePixelRatio()))
            self.assertNotEqual(frame.pixelColor(outside - offset), frame.pixelColor(outside + offset))
            self.assertEqual(frame.pixelColor(middle - offset), frame.pixelColor(middle + offset))

    def test_compact_icon_button_has_room_for_its_requested_icon(self) -> None:
        with self.controls(b'IconButton { glyph: "close"; size: 14; width: 28; height: 28 }') as (button,):
            for extent in ("availableWidth", "availableHeight"):
                self.assertGreaterEqual(button.property(extent), button.property("size"))

    def test_selected_text_stays_legible_across_theme_changes(self) -> None:
        hints = self.app.styleHints()
        self.addCleanup(hints.unsetColorScheme)
        with self.controls(b'TextField { text: "Solin" }') as (field,):
            for scheme in (Qt.ColorScheme.Dark, Qt.ColorScheme.Light):
                with self.subTest(scheme=scheme):
                    hints.setColorScheme(scheme)
                    foreground = luminance(field.property("selectedTextColor"))
                    background = luminance(field.property("selectionColor"))
                    low, high = sorted((foreground, background))
                    self.assertGreaterEqual((high + 0.05) / (low + 0.05), 4.5)

    def test_segmented_time_entry_and_wrapping(self) -> None:
        with self.controls(b"""
            TimePicker { value: "08:15"; twelveHour: false; onTimeEdited: t => value = t }
        """) as (picker,):
            picker.forceActiveFocus(Qt.FocusReason.TabFocusReason)
            for digit in "1930":
                self.key(Qt.Key["Key_" + digit])
            self.assertEqual(picker.property("value"), "19:30")
            self.key(Qt.Key.Key_Up)
            self.key(Qt.Key.Key_Left)
            self.key(Qt.Key.Key_Down)
            self.assertEqual(picker.property("value"), "18:31")
            picker.setProperty("value", "23:59")
            self.key(Qt.Key.Key_Up)
            self.key(Qt.Key.Key_Right)
            self.key(Qt.Key.Key_Up)
            self.assertEqual(picker.property("value"), "00:00")

    def test_invalid_minutes_can_be_retyped_without_leaving_the_field(self) -> None:
        with self.controls(b"""
            TimePicker { value: "19:30"; twelveHour: false; onTimeEdited: t => value = t }
        """) as (picker,):
            picker.forceActiveFocus(Qt.FocusReason.TabFocusReason)
            self.key(Qt.Key.Key_Right)
            self.key(Qt.Key.Key_6)
            self.key(Qt.Key.Key_9)
            self.assertEqual(picker.property("value"), "19:30")
            self.key(Qt.Key.Key_4)
            self.key(Qt.Key.Key_5)
            self.assertEqual(picker.property("value"), "19:45")

    def test_time_period_distinguishes_midnight_from_noon(self) -> None:
        with self.controls(b"""
            TimePicker { value: "00:05"; twelveHour: true; onTimeEdited: t => value = t }
        """) as (picker,):
            picker.forceActiveFocus(Qt.FocusReason.TabFocusReason)
            self.key(Qt.Key.Key_P)
            self.assertEqual(picker.property("value"), "12:05")
            self.key(Qt.Key.Key_A)
            self.assertEqual(picker.property("value"), "00:05")
            for digit in "1930":
                self.key(Qt.Key["Key_" + digit])
            self.assertEqual(picker.property("value"), "19:30")

    def test_time_wheel_preview_requires_confirmation(self) -> None:
        with self.controls(b"""
            TimePicker { value: "09:15"; twelveHour: false; onTimeEdited: t => value = t }
        """) as (picker,):
            picker.forceActiveFocus(Qt.FocusReason.TabFocusReason)
            self.key(Qt.Key.Key_F4)
            hours = self.window.activeFocusItem()
            self.assertIsNot(hours, picker)
            self.key(Qt.Key.Key_Down)
            self.key(Qt.Key.Key_Escape)
            self.assertEqual(picker.property("value"), "09:15")
            self.key(Qt.Key.Key_F4)
            minutes = self.key(Qt.Key.Key_Right)
            point = minutes.mapToScene(minutes.boundingRect().center())
            QTest.wheelEvent(self.window, point, QPoint(0, -120))
            self.assertEqual(picker.property("value"), "09:15")
            self.key(Qt.Key.Key_Return)
            self.assertEqual(picker.property("value"), "09:16")

    def test_scrollbar_has_clearance_without_resizing_content_on_overflow(self) -> None:
        with self.controls(b"""
            ScrollPane {
                width: 260
                height: 180
                contentHeight: height
                readonly property Item bar: ScrollBar.vertical
            }
            AppListView {
                width: 260
                height: 180
                model: 1
                delegate: Item { width: ListView.view.availableWidth; height: 40 }
                readonly property Item bar: ScrollBar.vertical
            }
        """) as (pane, rows):
            for view, prop, value in ((pane, "contentHeight", 720), (rows, "model", 20)):
                with self.subTest(prop=prop):
                    view.ensurePolished()
                    bar = view.property("bar")
                    self.assertFalse(bar.isVisible())
                    width = view.property("availableWidth")
                    view.setProperty(prop, value)
                    view.ensurePolished()
                    self.assertTrue(bar.isVisible())
                    self.assertEqual(view.property("availableWidth"), width)
                    self.assertGreater(bar.mapToItem(view, QPointF()).x(), width)

    def test_vertical_drag_scrolls_without_triggering_the_pressed_button(self) -> None:
        with self.controls(b"""
            ScrollPane {
                width: 260
                height: 180
                contentHeight: 720
                property alias activated: action.checked
                Button {
                    id: action
                    width: 180
                    height: 160
                    checkable: true
                }
            }
        """) as (pane,):
            pane.ensurePolished()
            start = pane.mapToScene(QPointF(60, 140)).toPoint()
            self.click(start)
            self.assertTrue(pane.property("activated"))
            QTest.mousePress(self.window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, start)
            for dy in range(15, 121, 15):
                QTest.mouseMove(self.window, start - QPoint(0, dy), 5)
            QTest.mouseRelease(
                self.window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, start - QPoint(0, 120)
            )
            self.assertGreater(pane.property("contentY"), 0)
            self.assertTrue(pane.property("activated"))
